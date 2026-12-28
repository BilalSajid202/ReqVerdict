"""AST index of the target project. Target code is parsed and never imported (TS-01)."""

from __future__ import annotations

import ast
import collections
import hashlib
import io
import pathlib
import re
import tokenize
from collections.abc import Iterator

_DYNAMIC = {"getattr", "eval", "exec", "__import__", "globals", "locals", "vars", "setattr", "compile"}
_TAG = re.compile(r"#\s*@requirement\s+([A-Za-z][\w./-]*(?:\s*,\s*[A-Za-z][\w./-]*)*)")
_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)


def module_name(rel: str, source_roots: list[str]) -> str | None:
    best: str | None = None
    for root in sorted((r.strip("/") for r in source_roots), key=len, reverse=True):
        if root in ("", "."):
            best = rel
            break
        if rel.startswith(root + "/"):
            best = rel[len(root) + 1:]
            break
    if best is None:
        return None
    parts = best.removesuffix(".py").split("/")
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts) if parts and all(p.isidentifier() for p in parts) else None


def is_test_file(rel: str) -> bool:
    name = rel.rsplit("/", 1)[-1]
    return name.startswith("test_") or name.endswith("_test.py")


_CACHE: collections.OrderedDict[tuple, dict] = collections.OrderedDict()  # Results by content, so an editor reparses only what changed.
_CACHE_FILES = 5000


def build(root: pathlib.Path, files: list[str], source_roots: list[str]) -> dict:
    """The result may share entries with later results. Do not modify it."""
    out: dict = {"symbols": {}, "tests": {}, "tags": [], "issues": [], "files": 0}
    for rel in files:
        if not rel.endswith(".py"):
            continue
        out["files"] += 1
        data = (root / rel).read_bytes()
        module = module_name(rel, source_roots)
        key = (rel, module, hashlib.sha256(data).digest())
        found = _CACHE.pop(key, None) or _read(rel, module, data)
        _CACHE[key] = found
        if len(_CACHE) > _CACHE_FILES:
            _CACHE.popitem(last=False)
        out["tests"] |= found["tests"]
        out["tags"] += found["tags"]
        out["issues"] += found["issues"]
        for symbol, entry in found["symbols"].items():
            if symbol in out["symbols"]:
                out["issues"].append({"code": "AMBIGUOUS_SYMBOL", "path": rel, "line": entry["line"], "message": f"{symbol} is defined more than once."})
                entry = entry | {"uncertain": [*entry["uncertain"], "defined more than once"]}
            out["symbols"][symbol] = entry
    return out


def _read(rel: str, module: str | None, data: bytes) -> dict:
    out: dict = {"symbols": {}, "tests": {}, "tags": [], "issues": []}
    try:
        encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
        text = data.decode(encoding)
        tree = ast.parse(data, filename=rel)
        _Module(out, rel, module, text).run(tree)
    except (SyntaxError, ValueError, UnicodeError, LookupError, RecursionError, MemoryError) as exc:
        return {"symbols": {}, "tests": {}, "tags": [], "issues": [{
            "code": "SYNTAX_ERROR", "path": rel, "line": getattr(exc, "lineno", None) or 1, "message": "The file cannot be parsed, so its functions are unknown."}]}
    return out


_NO_NODES = {int, str, type(None), ast.Load, ast.Store, ast.Del}


def _nodes(start: list, stop: tuple) -> Iterator[ast.AST]:
    """All nodes below `start`, without what lies inside a `stop` node. Much faster than ast.walk."""
    stack = start
    while stack:
        node = stack.pop()
        yield node
        kind = node.__class__
        if kind is ast.Name or kind is ast.Constant or isinstance(node, stop):
            continue
        for value in node.__dict__.values():
            if value.__class__ is list:
                if value:
                    stack += [v for v in value if isinstance(v, ast.AST)]
            elif value.__class__ not in _NO_NODES and isinstance(value, ast.AST):
                stack.append(value)


class _Module:
    def __init__(self, out: dict, rel: str, module: str | None, text: str):
        self.out, self.rel, self.module, self.text = out, rel, module, text
        self.constants: dict[str, dict] = {}
        self.imports: dict[str, str] = {}
        self.local: set[str] = set()
        self.functions: list[tuple[ast.AST, str, str]] = []

    def run(self, tree: ast.Module) -> None:
        for node in _nodes([tree], (ast.expr,)):  # Imports are statements.
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.imports[alias.asname or alias.name.split(".")[0]] = alias.name if alias.asname else alias.name.split(".")[0]
            elif isinstance(node, ast.ImportFrom):
                base = self._absolute(node)
                for alias in node.names:
                    if alias.name == "*":
                        self._issue("STAR_IMPORT", node.lineno, f"'from {base} import *' hides which names are used.")
                    else:
                        self.imports[alias.asname or alias.name] = f"{base}:{alias.name}"
        for node in tree.body:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) and node.value else []
            for target in targets:
                if isinstance(target, ast.Name):
                    try:
                        value = ast.literal_eval(node.value)
                    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
                        continue
                    if isinstance(value, (int, float, str, bool)):
                        self.constants[target.id] = {
                            "value": value if not isinstance(value, str) else value[:80], "line": node.lineno}
        self.local = {n.name for n in tree.body if isinstance(n, (*_FUNCTION, ast.ClassDef))}
        self._collect(tree.body, "", "module")
        for node, qualname, parent in self.functions:
            self._function(node, qualname, parent)
        if "@requirement" in self.text:
            self._tags()

    def _absolute(self, node: ast.ImportFrom) -> str:
        if not node.level:
            return node.module or ""
        base = (self.module or "").split(".")
        if not self.rel.endswith("__init__.py"):
            base = base[:-1]
        base = base[: len(base) - (node.level - 1)]
        return ".".join([*base, *( [node.module] if node.module else [])])

    def _issue(self, code: str, line: int, message: str) -> None:
        self.out["issues"].append({"code": code, "path": self.rel, "line": line, "message": message})

    def _collect(self, body: list[ast.stmt], prefix: str, parent: str) -> None:
        for node in body:
            if isinstance(node, _FUNCTION):
                self.functions.append((node, prefix + node.name, parent))
                self._collect(node.body, f"{prefix}{node.name}.<locals>.", "function")
            elif isinstance(node, ast.ClassDef):
                self._collect(node.body, f"{prefix}{node.name}.", "class" if parent != "function" else "function")
            else:  # Definitions inside if, try, with and loops.
                for field in ("body", "orelse", "finalbody", "handlers", "cases"):
                    for child in getattr(node, field, []) or []:
                        self._collect(child.body if isinstance(child, (ast.ExceptHandler, ast.match_case)) else [child], prefix, parent)

    def _function(self, node, qualname: str, parent: str) -> None:
        start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
        if is_test_file(self.rel) and node.name.startswith("test") and "<locals>" not in qualname:
            node_id = "::".join([self.rel, *qualname.split(".")])
            self.out["tests"][node_id] = {"path": self.rel, "line": node.lineno, "start": start, "end": node.end_lineno}
        decorators = [ast.unparse(d) for d in node.decorator_list]
        kind = "function" if parent == "module" else "nested" if parent == "function" else "method"
        if kind == "method" and any(d in ("staticmethod", "classmethod") for d in decorators):
            kind = next(d for d in decorators if d in ("staticmethod", "classmethod"))
        params = self._parameters(node.args, skip_first=kind in ("method", "classmethod"))
        constants, calls, uncertain, generator = {}, set(), [], False
        for child in _nodes(list(ast.iter_child_nodes(node)), (*_FUNCTION, ast.ClassDef, ast.Lambda)):
            if isinstance(child, ast.Name):
                if child.id in self.constants and isinstance(child.ctx, ast.Load):
                    constants[child.id] = self.constants[child.id]
            elif isinstance(child, ast.Call):
                self._call(child, calls, uncertain)
            elif isinstance(child, (ast.Yield, ast.YieldFrom)):
                generator = True
        if self.module is None:
            return
        symbol = f"{self.module}:{qualname}"
        entry = {
            "symbol": symbol, "path": self.rel, "line": node.lineno, "end": node.end_lineno, "start": start, "kind": kind,
            "async": isinstance(node, ast.AsyncFunctionDef), "generator": generator, "params": params,
            "constants": constants, "calls": sorted(calls), "decorators": decorators, "uncertain": uncertain,
        }
        if symbol in self.out["symbols"]:
            self._issue("AMBIGUOUS_SYMBOL", node.lineno, f"{symbol} is defined more than once.")
            entry["uncertain"].append("defined more than once")
        self.out["symbols"][symbol] = entry

    @staticmethod
    def _parameters(args: ast.arguments, skip_first: bool) -> dict:
        ordinary = [*((a, True) for a in args.posonlyargs), *((a, False) for a in args.args)]
        required = len(ordinary) - len(args.defaults)
        names = [{"name": a.arg, "positional": only, "required": i < required} for i, (a, only) in enumerate(ordinary)]
        names = names[1:] if skip_first else names
        names += [{"name": a.arg, "positional": False, "required": d is None} for a, d in zip(args.kwonlyargs, args.kw_defaults)]
        return {"names": names, "varargs": bool(args.vararg), "kwargs": bool(args.kwarg)}

    def _call(self, node: ast.Call, calls: set[str], uncertain: list[str]) -> None:
        target = node.func
        if isinstance(target, ast.Name):
            if target.id in _DYNAMIC:
                self._issue("DYNAMIC_DISPATCH", node.lineno, f"{target.id}() is resolved only at run time.")
                uncertain.append(f"{target.id}() at line {node.lineno}")
            elif target.id in self.imports:
                calls.add(self.imports[target.id])
            elif target.id in self.local and self.module:
                calls.add(f"{self.module}:{target.id}")
        elif isinstance(target, ast.Attribute):
            dotted = ast.unparse(target) if isinstance(target.value, (ast.Name, ast.Attribute)) else None
            head = dotted.split(".")[0] if dotted else None
            if dotted and dotted.endswith("import_module"):
                self._issue("DYNAMIC_DISPATCH", node.lineno, "import_module() is resolved only at run time.")
                uncertain.append(f"import_module() at line {node.lineno}")
            elif head in self.imports:
                calls.add(self.imports[head] + dotted[len(head):])
        else:
            self._issue("DYNAMIC_DISPATCH", node.lineno, "The called object is computed at run time.")
            uncertain.append(f"computed call at line {node.lineno}")

    def _tags(self) -> None:
        """Attach each '# @requirement' comment to the definition it precedes, shares a line with or sits inside."""
        spans = [(n.lineno, min([n.lineno, *(d.lineno for d in n.decorator_list)]), n.end_lineno, q) for n, q, _ in self.functions]
        lines = self.text.splitlines()
        try:
            tokens = list(tokenize.generate_tokens(io.StringIO(self.text).readline))
        except (tokenize.TokenError, IndentationError, SyntaxError):
            return
        for token in tokens:
            if token.type != tokenize.COMMENT or not (match := _TAG.match(token.string)):
                continue
            line = token.start[0]
            owner = None
            if not lines[line - 1][: token.start[1]].strip():
                following = line
                while following < len(lines) and (not lines[following].strip() or lines[following].strip().startswith("#")):
                    following += 1
                owner = next((q for _, start, _, q in spans if start == following + 1), None)
            if owner is None:
                around = [(start, q) for _, start, end, q in spans if start <= line <= end]
                owner = max(around)[1] if around else None
            targets = [t.strip() for t in match.group(1).split(",")]
            if owner is None:
                self._issue("UNATTACHED_TAG", line, f"The tag for {', '.join(targets)} is not next to a function.")
                continue
            node_id = "::".join([self.rel, *owner.split(".")])
            for target in targets:
                tag = {"requirement": target, "path": self.rel, "line": line}
                if node_id in self.out["tests"]:
                    self.out["tags"].append(tag | {"node_id": node_id})
                elif self.module:
                    self.out["tags"].append(tag | {"symbol": f"{self.module}:{owner}"})
