import ast
import json
import pathlib
import random

import pytest

from reqverdict.core import schema
from reqverdict.core.canonical import loads_strict, parse_iso
from reqverdict.core.errors import Invalid
from helpers import EXAMPLE, ROOT


@pytest.mark.parametrize("text, code", [
    ('{"a":1,"a":2}', "DUPLICATE_KEY"), ('{"a":NaN}', "INVALID_JSON"), ("{", "INVALID_JSON"), ("[" * 200_000, "INVALID_JSON"),
    (b'{"a":"\xff"}', "MALFORMED_ENCODING"), ('{"a":"\\ud800"}', "MALFORMED_ENCODING"), ("9" * 5000, "INVALID_JSON"),
])
def test_strict_json(text, code):
    with pytest.raises(Invalid) as caught:
        loads_strict(text)
    assert caught.value.code == code


def test_times_need_a_zone():
    with pytest.raises(Invalid):
        parse_iso("2027-01-01T00:00:00")
    assert parse_iso("2027-01-01T05:00:00+05:00") == parse_iso("2027-01-01T00:00:00Z")


def _mutate(value, rng):
    value = json.loads(json.dumps(value))
    nodes = []

    def walk(node):
        if isinstance(node, dict):
            for key in node:
                nodes.append((node, key))
                walk(node[key])
        elif isinstance(node, list):
            for i, item in enumerate(node):
                nodes.append((node, i))
                walk(item)
    walk(value)
    parent, key = rng.choice(nodes)
    action = rng.randrange(3)
    if action == 0:
        del parent[key]
    elif action == 1:
        parent[key] = rng.choice([None, True, -1, 0, 2**60, "", "x", "BR-1\n", [], {}, 1.5])
    elif isinstance(parent, dict):
        parent["extra"] = 1
    else:
        parent.append(parent[key])
    return value


def test_validator_agrees_with_jsonschema():
    jsonschema = pytest.importorskip("jsonschema")
    """Differential check against the reference implementation."""
    document = json.loads((EXAMPLE / "BRD.json").read_text("utf-8"))
    contract = schema.load("requirement.v1")
    reference = jsonschema.Draft202012Validator(contract)
    rng = random.Random(7)
    rejected = 0
    for _ in range(1500):
        sample = _mutate(document, rng)
        ours, theirs = not schema.errors(sample, contract), reference.is_valid(sample)
        if "\n" in json.dumps(sample).replace("\\n", "\n"):
            continue  # Python's reference library lets $ match before a trailing newline. We are stricter.
        assert ours == theirs, sample
        rejected += not ours
    assert rejected > 300


def test_every_schema_is_supported():
    jsonschema = pytest.importorskip("jsonschema")
    for path in (ROOT / "src/reqverdict/schemas").glob("*.json"):
        contract = schema.load(path.stem)
        jsonschema.Draft202012Validator.check_schema(contract)

        def walk(node):
            if isinstance(node, dict):
                if "type" in node and isinstance(node["type"], str) or "$ref" in node:
                    assert not set(node) - schema._KEYWORDS - schema._ANNOTATIONS, node
                for item in node.values():
                    walk(item)
            elif isinstance(node, list):
                for item in node:
                    walk(item)
        walk(contract)


LAYERS = [["core"], ["rules", "schemas"], ["importers", "codemap"], ["project"], ["runner"], ["evidence"], ["reports", "ai", "skills"],
          ["interfaces"]]


def test_dependencies_point_downward():
    rank = {name: i for i, names in enumerate(LAYERS) for name in names}
    base = ROOT / "src/reqverdict"
    for path in base.rglob("*.py"):
        parts = path.relative_to(base).parts
        if len(parts) < 2:
            continue
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.level == 2:
                targets = [node.module.split(".")[0]] if node.module else [a.name for a in node.names]
                for target in targets:
                    if target in rank:
                        assert rank[target] < rank[parts[0]] or target == parts[0], f"{path.name} imports {target}"


def test_only_the_ai_package_uses_the_network():
    base = pathlib.Path(ROOT / "src/reqverdict")
    for path in base.rglob("*.py"):
        if path.relative_to(base).parts[0] == "ai":
            continue
        for node in ast.walk(ast.parse(path.read_text("utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            assert not {n.split(".")[0] for n in names} & {"socket", "http", "urllib", "ssl", "requests", "httpx", "asyncio"}, path


def test_the_extension_ships_the_same_license():
    root = pathlib.Path(__file__).resolve().parents[2]
    assert (root / "LICENSE").read_text("utf-8") == (root / "extension/LICENSE").read_text("utf-8")
