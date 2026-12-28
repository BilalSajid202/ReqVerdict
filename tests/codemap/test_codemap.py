import pytest

from helpers import EXAMPLE, load
from reqverdict.codemap import bindings, generated, index, integrity
from reqverdict.core.errors import Invalid
from reqverdict.core.files import Excludes, walk
from reqverdict.rules import cases


def build(tmp_path, files):
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return index.build(tmp_path, walk(tmp_path, Excludes([])), [".", "src"])


def test_index_never_runs_the_module(tmp_path):
    found = build(tmp_path, {"src/pkg/__init__.py": "", "src/pkg/a.py": f"""
import pathlib
pathlib.Path({str(tmp_path / 'ran')!r}).write_text('x')
LIMIT = 5
class K:
    @staticmethod
    def s(x): return x
    def m(self, x): return x
def f(x, *, y=1): return helper(x) > LIMIT
def helper(x): return getattr(x, 'y')()
async def g(x): return x
""", "bad.py": "def ("})
    assert not (tmp_path / "ran").exists()
    entry = found["symbols"]["pkg.a:f"]
    assert entry["constants"]["LIMIT"]["value"] == 5 and entry["calls"] == ["pkg.a:helper"]
    assert found["symbols"]["pkg.a:K.s"]["kind"] == "staticmethod" and found["symbols"]["pkg.a:g"]["async"]
    assert {i["code"] for i in found["issues"]} == {"SYNTAX_ERROR", "DYNAMIC_DISPATCH"}


REQS = load(EXAMPLE / "BRD.csv").requirements


def resolve(index_, *items, reqs=REQS):
    return bindings.resolve(reqs, {"bindings": list(items)}, index_)


def test_tags_manifest_and_test_nodes(tmp_path):
    found = build(tmp_path, {
        "a.py": "# @requirement BR-004\n@staticmethod\ndef f(amount_cents): return 0\n# @requirement BR-999\ndef g(amount_cents): pass\nx = 1  # @requirement BR-004\n",
        "tests/test_a.py": "class TestA:\n    def test_x(self):  # @requirement BR-004/AC-01\n        assert True\n",
        "b.py": "def h(cents): return 0\n",
    })
    out = resolve(found, {"criterion": "BR-004/AC-01", "symbol": "b:h", "args": {"amount_cents": "cents"}})
    assert sorted(b["symbol"] for b in out["symbols"]) == ["a:f", "b:h"]
    assert out["tests"][0]["node_id"] == "tests/test_a.py::TestA::test_x" and not out["unmapped"]
    assert [p["code"] for p in out["problems"]] == ["UNKNOWN_CRITERION"]
    assert "UNATTACHED_TAG" in {i["code"] for i in found["issues"]}


@pytest.mark.parametrize("source, symbol, args, code", [
    ("async def f(amount_cents): pass", "a:f", None, "UNSUPPORTED_CALLABLE"), ("def f(amount_cents): yield 1", "a:f", None, "UNSUPPORTED_CALLABLE"),
    ("class A:\n def f(self, amount_cents): pass", "a:A.f", None, "UNSUPPORTED_CALLABLE"), ("def f(x): pass", "a:f", None, "ARGUMENT_MISMATCH"),
    ("def f(amount_cents, other): pass", "a:f", None, "ARGUMENT_MISMATCH"), ("f = lambda amount_cents: 0", "a:f", None, "UNKNOWN_SYMBOL"),
    ("def f(x): pass", "a:f", {"nope": "x"}, "UNKNOWN_INPUT"),
])
def test_unusable_symbols_stay_unmapped(tmp_path, source, symbol, args, code):
    entry = {"criterion": "BR-004/AC-01", "symbol": symbol} | ({"args": args} if args else {})
    out = resolve(build(tmp_path, {"a.py": source}), entry)
    assert [p["code"] for p in out["problems"]] == [code] and out["unmapped"] == ["BR-004/AC-01"]


def test_suggestions_rank_the_right_function():
    found = index.build(EXAMPLE, walk(EXAMPLE, Excludes(["__pycache__"])), ["."])
    ranked = bindings.suggest(REQS, found)[0]["candidates"]
    assert ranked[0]["symbol"] == "services.discount:calculate_discount"


def test_generated_tests_are_deterministic_and_respect_edits(tmp_path):
    found = build(tmp_path, {"a.py": "# @requirement BR-004\ndef f(amount_cents, /): return 0\n", "out/mine.py": "x"})
    files = generated.render(resolve(found), cases.generate(REQS))
    assert files == generated.render(resolve(found), cases.generate(REQS))
    (name,) = files
    assert "target(values['amount_cents'])" in files[name]
    compile(files[name], name, "exec")
    generated.write(tmp_path, "out", files)
    generated.write(tmp_path, "out", files)
    path = tmp_path / "out" / name
    path.write_text(path.read_text().replace("10001", "10002"))
    with pytest.raises(Invalid):
        generated.write(tmp_path, "out", files)
    assert (tmp_path / "out/mine.py").read_text() == "x"


def compare(old, new, path="tests/test_a.py"):
    return [(f["code"], f["material"]) for f in integrity.compare({path: old.encode()}, {path: new.encode()} if new is not None else {})]


BASE = "def test_a():\n    assert f(1) == 10\n    assert f(2) == 20\n"


@pytest.mark.parametrize("new, code", [
    (None, "FILE_REMOVED"), ("", "TEST_REMOVED"), (BASE.replace("== 10", ">= 10"), "WEAKER_COMPARISON"), (BASE.replace("== 10", "== 11"), "EXPECTED_CHANGED"),
    ("def test_a():\n    assert f(1) == 10\n", "CHECK_REMOVED"), ("import pytest\n@pytest.mark.skip\n" + BASE, "NEW_SKIP"),
    (BASE.replace("    assert f(1) == 10\n", "    try:\n        assert f(1) == 10\n    except AssertionError:\n        pass\n"), "FAILURE_HIDDEN"),
    (BASE.replace("assert f(1) == 10", "assert f(1)"), "WEAKER_COMPARISON"), (BASE.replace("f(1) == 10", "f(1) == f(1)"), "WEAKER_COMPARISON"),
    (BASE.replace("f(1) == 10", "f(1) == approx(10)"), "WEAKER_COMPARISON"), (BASE.replace("f(1) == 10", "f(1) == 10 or True"), "WEAKER_COMPARISON"),
    (BASE.replace("    assert f(1)", "    return\n    assert f(1)", 1), "FAILURE_HIDDEN"), ("collect_ignore = ['x']\n" + BASE, "DISCOVERY_NARROWED"),
    ("def test_a():\n    assert f(9) == 10\n    assert f(2) == 20\n", "EXPECTED_CHANGED"), ("f = lambda x: x * 10\n" + BASE, "FIXTURE_CHANGED"),
    ("import pytest\npytestmark = pytest.mark.xfail\n" + BASE, "NEW_SKIP"),
])
def test_weakening_is_material(new, code):
    assert (code, True) in compare(BASE, new)


def test_harmless_edits_are_not_material():
    assert compare(BASE, BASE + "# note\n") == []
    assert compare(BASE, BASE + "def test_b():\n    assert 1 == 1\n") == [("TEST_CHANGED", False)]
    assert all(not m for _, m in compare(BASE, "import os\n" + BASE))


def test_reduced_parameters_and_narrowed_config():
    old = "@pytest.mark.parametrize('x', [1, 2, 3])\ndef test_a(x):\n    assert x\n"
    assert ("PARAMETERS_REDUCED", True) in compare(old, old.replace("2, ", ""))
    assert ("PARAMETERS_CHANGED", False) in compare(old, old.replace("3]", "3, 4]"))
    assert compare("[tool.pytest.ini_options]\naddopts=''\n", "[tool.pytest.ini_options]\naddopts='-k fast'\n", "pyproject.toml") == [("DISCOVERY_NARROWED", True)]
    assert compare("[project]\nname='a'\n", "[project]\nname='b'\n", "pyproject.toml") == []
