"""Deterministic case generation from approved rules and examples only (TS-03, TS-04)."""

from __future__ import annotations

from ..core.canonical import digest
from ..core.errors import Incomplete
from . import analysis
from .model import criteria_of, key_of, outcome


def generate(requirements: list[dict]) -> list[dict]:
    out: list[dict] = []
    for requirement, criterion in criteria_of(requirements):
        if criterion["kind"] == "table":
            findings, complete = analysis.analyze_criterion(requirement, criterion)
            blocking = [f for f in findings if f["severity"] == analysis.BLOCKING]
            if blocking or not complete:
                raise Incomplete("RULES_NOT_READY", f"{key_of(requirement, criterion)} cannot generate cases. {blocking[0]['message']}",
                                 "Run 'reqverdict analyze' and correct the source.")
            out += criterion_cases(requirement, criterion)
    return out


def criterion_cases(requirement: dict, criterion: dict) -> list[dict]:
    key = key_of(requirement, criterion)
    found: dict[str, dict] = {}

    def add(values: dict, expected: dict, reason: str, rule: str | None, example: str | None = None) -> None:
        typed = outcome(expected, values)
        ident = digest({"criterion": key, "input": values, "expected": typed})[:12]
        case = found.setdefault(ident, {
            "id": f"C-{ident}", "criterion": key, "input": values, "expected": typed, "tolerance": criterion["tolerance"],
            "rules": [], "examples": [], "reasons": [],
        })
        for field, value in (("rules", rule), ("examples", example), ("reasons", reason)):
            if value and value not in case[field]:
                case[field].append(value)

    rows = criterion["rows"]
    names = [i["name"] for i in criterion["inputs"]]
    if len(names) == 1 and criterion["inputs"][0]["type"] == "integer":
        for row in rows:
            condition = row["when"][names[0]]
            for value, reason in _points(condition["min"], condition["max"]):
                add({names[0]: value}, row["expected"], reason, row["id"])
    else:
        axes, _ = analysis.cells(criterion)
        for cell, hits in analysis.covering(criterion, axes):
            row = rows[hits[0]]  # Analysis has proved that exactly one row matches.
            base = {n: (c[0] if isinstance(c, tuple) else c) for n, c in zip(names, cell)}
            add(base, row["expected"], "partition representative", row["id"])
            for name, category in zip(names, cell):
                if isinstance(category, tuple):
                    for value, reason in _points(*category):
                        add(base | {name: value}, row["expected"], f"{name} {reason}", row["id"])
    for example in criterion["examples"]:
        rule = next((r["id"] for r in rows if not example["out_of_domain"] and analysis.matches(r, example["input"])), None)
        add(example["input"], example["expected"], "approved example", rule, example["id"])
    return sorted(found.values(), key=lambda c: (_order(c["input"]), c["id"]))


def _points(low: int, high: int):
    """Both ends, their neighbors inside the partition and a midpoint. The adjacent row supplies the outer neighbors."""
    seen: set[int] = set()
    for value, reason in ((low, "lower boundary"), (high, "upper boundary"), (low + 1, "lower neighbor"),
                          (high - 1, "upper neighbor"), ((low + high) // 2, "representative")):
        if low <= value <= high and value not in seen:
            seen.add(value)
            yield value, reason


def _order(values: dict) -> list:
    return [(k, isinstance(v, str), v) for k, v in sorted(values.items())]
