"""Normalized requirement model.

Normalized records are plain dictionaries so that they serialize and hash the same way everywhere.
A row condition is always {"min", "max"} for integers or {"in": [...]} for enumerations and booleans.
A missing condition means that the row applies to every value of that input.
"""

from __future__ import annotations

import functools
import json
from decimal import Decimal
from typing import Any, Iterator

from ..core.canonical import canonical, clone, digest
from ..core.errors import Invalid

PRIORITIES = ("critical", "high", "medium", "low")
# Matching these would accept nearly any crash as the approved outcome.
TOO_BROAD_EXCEPTIONS = {"Exception", "BaseException", "object", "ExceptionGroup", "BaseExceptionGroup"}


def _fail(where: str, message: str, action: str = "Correct the source and import it again.") -> Invalid:
    return Invalid("INVALID_RULE", f"{where}: {message}", action)


def normalize_requirement(raw: dict, source: dict | None = None) -> dict:
    """Turn a schema-valid requirement into its normalized form. Never fills in missing behavior."""
    where = raw["id"]
    seen: set[str] = set()
    criteria = []
    for criterion in raw["criteria"]:
        if criterion["id"] in seen:
            raise Invalid("DUPLICATE_ID", f"{where} repeats the criterion ID {criterion['id']}.", "Give each criterion its own ID.")
        seen.add(criterion["id"])
        criteria.append(normalize_criterion(criterion, f"{where}/{criterion['id']}"))
    return {
        "id": raw["id"], "revision": raw["revision"], "priority": raw["priority"], "title": raw.get("title", ""),
        "text": raw["text"], "criteria": criteria, "source": source,
    }


def normalize_criterion(raw: dict, where: str) -> dict:
    out: dict[str, Any] = {"id": raw["id"], "kind": raw["kind"], "text": raw.get("text", "")}
    table_fields = {"input", "inputs", "unit", "output", "tolerance", "rows", "examples"} & set(raw)
    if raw["kind"] != "table":
        if table_fields:
            raise _fail(where, f"a {raw['kind']} criterion cannot have {sorted(table_fields)}.")
        if not out["text"].strip():
            raise _fail(where, f"a {raw['kind']} criterion needs text.")
        return out
    if ("input" in raw) == ("inputs" in raw):
        raise _fail(where, "a table needs exactly one of 'input' or 'inputs'.")
    inputs = [_normalize_input(i, where) for i in ([raw["input"]] if "input" in raw else raw["inputs"])]
    names = [i["name"] for i in inputs]
    if len(set(names)) != len(names):
        raise _fail(where, "an input name is repeated.")
    out |= {
        "inputs": inputs, "unit": raw.get("unit"), "output": raw.get("output"), "tolerance": raw.get("tolerance"),
        "rows": [], "examples": [],
    }
    row_ids: set[str] = set()
    for row in raw.get("rows", []):
        spot = f"{where}/{row['id']}"
        if row["id"] in row_ids:
            raise Invalid("DUPLICATE_ID", f"{where} repeats the rule ID {row['id']}.", "Give each rule its own ID.")
        row_ids.add(row["id"])
        out["rows"].append({
            "id": row["id"], "when": _normalize_when(row, inputs, spot),
            "expected": normalize_expected(row["expected"], out, spot), "source": row.get("source"),
        })
    example_ids: set[str] = set()
    for example in raw.get("examples", []):
        spot = f"{where}/{example['id']}"
        if example["id"] in example_ids:
            raise Invalid("DUPLICATE_ID", f"{where} repeats the example ID {example['id']}.", "Give each example its own ID.")
        example_ids.add(example["id"])
        out["examples"].append(_normalize_example(example, out, spot))
    return out


def _normalize_input(raw: dict, where: str) -> dict:
    name, kind = raw["name"], raw["type"]
    if kind == "integer":
        if "values" in raw or "min" not in raw or "max" not in raw:
            raise _fail(where, f"integer input {name} needs 'min' and 'max' only.")
        if raw["min"] > raw["max"]:
            raise _fail(where, f"the domain of {name} has a minimum above its maximum.")
        return {"name": name, "type": kind, "min": raw["min"], "max": raw["max"]}
    if "min" in raw or "max" in raw:
        raise _fail(where, f"{kind} input {name} cannot have numeric bounds.")
    if kind == "enum":
        if "values" not in raw:
            raise _fail(where, f"enum input {name} needs its allowed 'values'.")
        return {"name": name, "type": kind, "values": list(raw["values"])}
    if "values" in raw:
        raise _fail(where, f"boolean input {name} cannot declare values.")
    return {"name": name, "type": kind}


def domain_values(spec: dict) -> list:
    return [False, True] if spec["type"] == "boolean" else list(spec["values"])


def _normalize_when(row: dict, inputs: list[dict], where: str) -> dict:
    by_name = {i["name"]: i for i in inputs}
    when = dict(row.get("when", {}))
    if "min" in row or "max" in row:
        if when or len(inputs) != 1 or inputs[0]["type"] != "integer":
            raise _fail(where, "'min' and 'max' on a row need exactly one integer input and no 'when'.")
        when = {inputs[0]["name"]: {k: row[k] for k in ("min", "max") if k in row}}
    if not when and len(inputs) == 1:
        raise _fail(where, "the row has no condition.")
    out = {}
    for name, condition in when.items():
        spec = by_name.get(name)
        if spec is None:
            raise _fail(where, f"the condition names an undeclared input {name}.")
        if spec["type"] == "integer":
            if set(condition) != {"min", "max"}:
                raise _fail(where, f"{name} needs both inclusive bounds.")
            if condition["min"] > condition["max"]:
                raise _fail(where, f"{name} has a lower bound above its upper bound.")
            out[name] = {"min": condition["min"], "max": condition["max"]}
        else:
            if set(condition) != {"in"}:
                raise _fail(where, f"{name} needs a list of values under 'in'.")
            allowed = domain_values(spec)
            chosen = condition["in"]
            if any(not _member(v, allowed) for v in chosen):
                raise _fail(where, f"{name} uses a value outside its declared domain.")
            out[name] = {"in": [v for v in allowed if _member(v, chosen)]}
    return out


def _member(value: Any, options: list) -> bool:
    return any(type(value) is type(o) and value == o for o in options)


def normalize_expected(raw: dict, criterion: dict, where: str) -> dict:
    if "constant" in raw:
        return {"constant": raw["constant"]}
    if "decimal" in raw:
        return {"decimal": _plain(Decimal(raw["decimal"]))}
    if "enum" in raw:
        output = criterion["output"]
        if not output or raw["enum"] not in output["values"]:
            raise _fail(where, f"the outcome {raw['enum']!r} is not in the declared output values.")
        return {"enum": raw["enum"]}
    if "raises" in raw:
        if raw["raises"].rsplit(".", 1)[-1] in TOO_BROAD_EXCEPTIONS:
            raise _fail(where, f"{raw['raises']} would accept almost any crash.", "Name the specific approved exception.")
        return {"raises": raw["raises"]}
    integers = [i["name"] for i in criterion["inputs"] if i["type"] == "integer"]
    of = raw.get("of") or (integers[0] if len(integers) == 1 else None)
    if of not in integers:
        raise _fail(where, "a percentage needs an integer input. Name it with 'of' when there are several.")
    return {"percent": raw["percent"], "round": raw["round"], "of": of}


def _normalize_example(raw: dict, criterion: dict, where: str) -> dict:
    specs = {i["name"]: i for i in criterion["inputs"]}
    if set(raw["input"]) != set(specs):
        raise _fail(where, "the example must give a value for every declared input.")
    for name, value in raw["input"].items():
        wanted = {"integer": int, "boolean": bool, "enum": str}[specs[name]["type"]]
        if type(value) is not wanted:
            raise _fail(where, f"the example value for {name} has the wrong type.")
    inside = in_domain(criterion, raw["input"])
    flagged = raw.get("out_of_domain", False)
    if inside == flagged:
        raise _fail(where, "the example is outside the declared domain. Set 'out_of_domain' to approve its outcome."
                    if not inside else "the example is inside the declared domain but is marked 'out_of_domain'.")
    return {"id": raw["id"], "input": dict(raw["input"]), "expected": normalize_expected(raw["expected"], criterion, where),
            "out_of_domain": flagged}


def in_domain(criterion: dict, values: dict) -> bool:
    for spec in criterion["inputs"]:
        value = values[spec["name"]]
        if spec["type"] == "integer":
            if not spec["min"] <= value <= spec["max"]:
                return False
        elif not _member(value, domain_values(spec)):
            return False
    return True


def matches(row: dict, values: dict) -> bool:
    for name, condition in row["when"].items():
        if "in" in condition:
            if not _member(values[name], condition["in"]):
                return False
        elif not condition["min"] <= values[name] <= condition["max"]:
            return False
    return True


def _plain(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def apply_percent(value: int, percent: int, rounding: str) -> int:
    """Exact integer arithmetic. half_up rounds ties away from zero, as decimal.ROUND_HALF_UP does."""
    product = value * percent
    quotient, remainder = divmod(product, 100)
    if rounding == "floor" or remainder == 0:
        return quotient
    if rounding == "ceil":
        return quotient + 1
    if rounding == "truncate":
        return quotient if product > 0 else quotient + 1
    if remainder != 50:
        return quotient + (remainder > 50)
    if rounding == "half_even":
        return quotient + quotient % 2
    return quotient + (product > 0)


def outcome(expected: dict, values: dict) -> dict:
    """The typed outcome that an approved operation gives for one concrete input."""
    if "constant" in expected:
        value = expected["constant"]
        kind = "boolean" if isinstance(value, bool) else "integer" if isinstance(value, int) else "string"
        return {"type": kind, "value": value}
    if "decimal" in expected:
        return {"type": "decimal", "value": expected["decimal"]}
    if "enum" in expected:
        return {"type": "string", "value": expected["enum"]}
    if "raises" in expected:
        return {"type": "raises", "value": expected["raises"]}
    return {"type": "integer", "value": apply_percent(values[expected["of"]], expected["percent"], expected["round"])}


def describe_expected(expected: dict) -> str:
    if "percent" in expected:
        return f"{expected['percent']}% of {expected['of']}, round {expected['round']}"
    if "raises" in expected:
        return f"raises {expected['raises']}"
    kind, value = next(iter(expected.items()))
    if kind == "constant":
        return canonical(value)
    return f"{kind} {value}"


def describe_condition(row: dict) -> str:
    parts = []
    for name, condition in row["when"].items():
        parts.append(f"{name} in {', '.join(str(v) for v in condition['in'])}" if "in" in condition
                     else f"{condition['min']} <= {name} <= {condition['max']}")
    return " and ".join(parts) or "any input"


def meaning(requirement: dict) -> dict:
    """What the reviewer approves. Excludes provenance, revision and row order."""
    out = {k: requirement[k] for k in ("id", "priority", "title", "text")}
    out["criteria"] = sorted((criterion_meaning(c) for c in requirement["criteria"]), key=lambda c: c["id"])
    return out


def criterion_meaning(criterion: dict) -> dict:
    out = clone(criterion)
    if out["kind"] == "table":
        out["inputs"].sort(key=lambda i: i["name"])
        for spec in out["inputs"]:
            if "values" in spec:
                spec["values"].sort()
        if out["output"]:
            out["output"]["values"].sort()
        for row in out["rows"]:
            row.pop("source", None)
            for condition in row["when"].values():
                if "in" in condition:
                    condition["in"].sort(key=canonical)
        out["rows"].sort(key=lambda r: r["id"])
        out["examples"].sort(key=lambda e: e["id"])
    return out


def meaning_digest(requirement: dict) -> str:
    return _meaning_digest(json.dumps(requirement, ensure_ascii=False))


@functools.lru_cache(maxsize=20_000)
def _meaning_digest(requirement: str) -> str:
    """Remembered by content, because one evaluation compares each requirement several times."""
    return digest(meaning(json.loads(requirement)))


def criteria_of(requirements: list[dict]) -> Iterator[tuple[dict, dict]]:
    for requirement in requirements:
        for criterion in requirement["criteria"]:
            yield requirement, criterion


def key_of(requirement: dict, criterion: dict) -> str:
    return f"{requirement['id']}/{criterion['id']}"
