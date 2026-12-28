"""Compare protected tests with the current ones and report weakening (TS-07). Purely static."""

from __future__ import annotations

import ast
import configparser
import tomllib

from ..core.canonical import canonical, digest, digest_bytes
from .index import is_test_file

CONFIG_FILES = ("pytest.ini", ".pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg", "pytest.toml", ".pytest.toml")
_SKIPS = ("skip", "skipif", "xfail", "importorskip")
# How much a comparison pins down. A replacement with a lower rank accepts more values.
_STRENGTH = {"Eq": 5, "Is": 5, "Lt": 3, "LtE": 3, "Gt": 3, "GtE": 3, "In": 2, "NotEq": 1, "IsNot": 1, "NotIn": 1}
_COLLECTION_HOOKS = {"pytest_collection_modifyitems", "pytest_ignore_collect", "pytest_runtest_makereport", "pytest_runtest_call",
                     "pytest_pyfunc_call", "pytest_runtest_protocol", "pytest_generate_tests", "pytest_deselected", "pytest_assertrepr_compare"}


def compare(old: dict[str, bytes], new: dict[str, bytes]) -> list[dict]:
    """Findings for every protected file. Each ID depends on both versions, so a decision never carries over to another edit."""
    out: list[dict] = []
    for path in sorted(old):
        before, after = old[path], new.get(path)
        if before == after:
            continue

        def add(code: str, message: str, old_line: int | None = None, new_line: int | None = None, material: bool = True, test: str | None = None,
                path=path, before=before, after=after) -> None:
            record = {"code": code, "path": path, "old_line": old_line, "new_line": new_line, "material": material, "test": test, "message": message}
            record["id"] = "T-" + digest([record, digest_bytes(before), digest_bytes(after or b"")])[:12]
            out.append(record)

        if after is None:
            add("FILE_REMOVED", "A protected test file was removed.")
        elif path.rsplit("/", 1)[-1] in CONFIG_FILES:
            _config(path, before, after, add)
        elif not path.endswith(".py"):
            add("FIXTURE_CHANGED", "Protected test data changed.")
        else:
            try:
                a, b = ast.parse(before), ast.parse(after)
            except (SyntaxError, ValueError, RecursionError):
                add("TEST_UNREADABLE", "A version of the file cannot be parsed, so the change cannot be classified.")
                continue
            if ast.dump(a) == ast.dump(b):
                continue  # Only comments or formatting changed.
            count = len(out)
            _python(path, a, b, add)
            if len(out) == count:
                add("TEST_CHANGED", "The file changed without a recognized weakening.", material=not is_test_file(path))
    for path in sorted(set(new) - set(old)):
        # A new test or data file is harmless. New shared configuration can change how every approved test runs.
        name = path.rsplit("/", 1)[-1]
        if name == "conftest.py" or (name in CONFIG_FILES and pytest_settings(path, new[path]) != {}):
            record = {"code": "DISCOVERY_NARROWED", "path": path, "old_line": None, "new_line": 1, "material": True, "test": None,
                      "message": "This new file can change how the approved tests are collected or run."}
            out.append(record | {"id": "T-" + digest([record, digest_bytes(new[path])])[:12]})
    return out


def _tests(tree: ast.Module) -> dict[str, ast.AST]:
    found: dict[str, ast.AST] = {}

    def visit(body, prefix):
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test"):
                found[prefix + node.name] = node
            elif isinstance(node, ast.ClassDef):
                visit(node.body, f"{prefix}{node.name}.")
    visit(tree.body, "")
    return found


def _python(path: str, old: ast.Module, new: ast.Module, add) -> None:
    before, after = _tests(old), _tests(new)
    for name, node in before.items():
        if name not in after:
            add("TEST_REMOVED", f"{name} was removed or renamed.", node.lineno, None, test=name)
            continue
        _function(name, node, after[name], add)
    old_rest, new_rest = _outside(old), _outside(new)
    if old_rest != new_rest:
        hooks = {n.name for n in new.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))} & _COLLECTION_HOOKS
        hooks |= {t.id for n in new.body if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name) and t.id.startswith("collect_ignore")}
        if hooks:
            add("DISCOVERY_NARROWED", f"The file now controls collection or reporting: {', '.join(sorted(hooks))}.")
        elif any(s in new_rest and new_rest.count(s) > old_rest.count(s) for s in ("'skip'", "'skipif'", "'xfail'", "'importorskip'")):
            add("NEW_SKIP", "The module now skips tests or expects them to fail.")
        else:
            add("FIXTURE_CHANGED", "Code shared by the tests changed.", material=not _only_additions(old, new))


def _outside(tree: ast.Module) -> str:
    tests = {id(n) for n in _tests(tree).values()}

    def strip(body):
        for node in body:
            if id(node) in tests:
                continue
            if isinstance(node, ast.ClassDef):
                yield "class " + node.name + "".join(ast.dump(d) for d in node.decorator_list + node.bases)
                yield from strip(node.body)
            else:
                yield ast.dump(node)
    return "\n".join(strip(tree.body))


def _only_additions(old: ast.Module, new: ast.Module) -> bool:
    """True when nothing shared was altered, and what was added is only imports or new helper functions."""
    before, after = _outside(old).splitlines(), _outside(new).splitlines()
    rest = iter(after)
    if not all(line in rest for line in before):
        return False
    extra = [line for line in after if line not in before]
    names = {n.name for n in ast.walk(old) if isinstance(n, ast.FunctionDef)}
    return all(line.startswith(("Import(", "ImportFrom(")) or (line.startswith("FunctionDef(") and "decorator_list=[]" in line
               and not any(f"name='{n}'" in line for n in names)) for line in extra)


def _function(name: str, old, new, add) -> None:
    if ast.dump(old) == ast.dump(new):
        return
    count = [0]

    def report(*args, **kw):
        count[0] += 1
        add(*args, **kw, test=name)

    for marker in _SKIPS:
        if _uses(new, marker) > _uses(old, marker):
            report("NEW_SKIP", f"{name} now uses {marker}.", old.lineno, new.lineno)
    before, after = _checks(old), _checks(new)
    if len(after) < len(before):
        report("CHECK_REMOVED", f"{name} has {len(after)} checks. It had {len(before)}.", old.lineno, new.lineno)
    for a, b in zip(before, after):
        if a["text"] == b["text"]:
            continue
        if b["strength"] < a["strength"]:
            report("WEAKER_COMPARISON", f"{name}: '{a['source']}' became '{b['source']}'.", a["line"], b["line"])
        elif a["literals"] != b["literals"]:
            report("EXPECTED_CHANGED", f"{name}: '{a['source']}' became '{b['source']}'.", a["line"], b["line"])
        else:
            report("CHECK_CHANGED", f"{name}: '{a['source']}' became '{b['source']}'.", a["line"], b["line"])
    if _swallows(new) > _swallows(old):
        report("FAILURE_HIDDEN", f"{name} now catches or suppresses errors.", old.lineno, new.lineno)
    if _early_exits(new) > _early_exits(old):
        report("FAILURE_HIDDEN", f"{name} can now return before its checks run.", old.lineno, new.lineno)
    before_params, after_params = _parameters(old), _parameters(new)
    if before_params != after_params:
        kept = sum(len(v) for v in after_params.values()) >= sum(len(v) for v in before_params.values()) and all(
            all(item in after_params.get(k, []) for item in v) for k, v in before_params.items())
        report("PARAMETERS_CHANGED" if kept else "PARAMETERS_REDUCED",
               f"{name} has {'more' if kept else 'fewer or different'} parameter cases.", old.lineno, new.lineno, not kept)
    if not count[0]:
        report("TEST_CHANGED", f"{name} changed outside its checks.", old.lineno, new.lineno)


def _uses(node: ast.AST, name: str) -> int:
    return sum(isinstance(n, ast.Attribute) and n.attr == name or isinstance(n, ast.Name) and n.id == name for n in ast.walk(node))


def _swallows(node: ast.AST) -> int:
    return sum(isinstance(n, (ast.Try, ast.TryStar)) for n in ast.walk(node)) + _uses(node, "suppress")


def _early_exits(node: ast.AST) -> int:
    return sum(isinstance(n, ast.Return) for n in ast.walk(node))


def _checks(node: ast.AST) -> list[dict]:
    found = []
    for child in ast.walk(node):
        if isinstance(child, ast.Assert):
            strength = _strength(child.test)
        elif isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute) and (
                child.func.attr.startswith("assert") or child.func.attr in ("raises", "warns", "fail")):
            strength = 5
            if child.func.attr == "raises" and child.args and ast.unparse(child.args[0]) in ("Exception", "BaseException"):
                strength = 1
        else:
            continue
        shown = child.test if isinstance(child, ast.Assert) else child
        found.append({"line": child.lineno, "strength": strength, "text": ast.dump(shown), "source": ast.unparse(shown)[:120],
                      "literals": sorted(canonical(repr(n.value)) for n in ast.walk(shown) if isinstance(n, ast.Constant))})
    return sorted(found, key=lambda c: c["line"])


def _strength(test: ast.expr) -> int:
    if isinstance(test, ast.Constant):
        return 0
    if isinstance(test, ast.BoolOp):
        values = [_strength(v) for v in test.values]
        return max(values) + len(values) - 1 if isinstance(test.op, ast.And) else 1
    if isinstance(test, ast.Compare):
        rank = min(_STRENGTH[type(o).__name__] for o in test.ops)
        loose = any(isinstance(n, ast.Call) and ast.unparse(n.func).endswith(("approx", "isclose")) for n in ast.walk(test))
        same = len(test.comparators) == 1 and ast.dump(test.left) == ast.dump(test.comparators[0])
        return 0 if same else min(rank, 4) if loose else rank
    if isinstance(test, ast.Call) and ast.unparse(test.func).endswith("isclose"):
        return 4
    return 1


def _parameters(node) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for decorator in node.decorator_list:
        if isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute) and decorator.func.attr == "parametrize":
            values = decorator.args[1] if len(decorator.args) > 1 else next((k.value for k in decorator.keywords if k.arg == "argvalues"), None)
            name = ast.unparse(decorator.args[0]) if decorator.args else "?"
            out[name] = [ast.dump(e) for e in values.elts] if isinstance(values, (ast.List, ast.Tuple)) else [ast.dump(values)] if values else []
    return out


def _config(path: str, before: bytes, after: bytes, add) -> None:
    old, new = pytest_settings(path, before), pytest_settings(path, after)
    if old is None or new is None:
        add("DISCOVERY_NARROWED", "The pytest configuration cannot be read.")
        return
    for key in sorted(set(old) | set(new)):
        if old.get(key) != new.get(key):
            add("DISCOVERY_NARROWED", f"The pytest option {key} changed from {old.get(key)!r} to {new.get(key)!r}.")


def pytest_settings(path: str, data: bytes) -> dict | None:
    name = path.rsplit("/", 1)[-1]
    try:
        text = data.decode("utf-8-sig")
        if name.endswith(".toml"):
            parsed = tomllib.loads(text)
            if name != "pyproject.toml":
                return dict(parsed.get("pytest", {}))
            table = parsed.get("tool", {}).get("pytest", {})
            return dict(table.get("ini_options", {})) | {k: v for k, v in table.items() if k != "ini_options"}
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        parser.read_string(text)
        section = "tool:pytest" if name == "setup.cfg" else "pytest"
        return dict(parser[section]) if parser.has_section(section) else {}
    except (UnicodeError, tomllib.TOMLDecodeError, configparser.Error, AttributeError):
        return None
