"""Exhaustive gap and overlap analysis over declared finite domains (RU-02, RU-03)."""

from __future__ import annotations

import bisect
import heapq
import itertools
import operator
from typing import Any

from ..core.canonical import digest
from ..core.errors import Invalid
from . import language
from .model import criteria_of, domain_values, matches, outcome

COMBINATION_CAP = 10_000
PAIR_CAP = 20_000  # Overlapping pairs compared per criterion. Reaching it blocks approval.
REPORT_CAP = 200  # Findings listed per criterion and code. The total is always reported.
BLOCKING, SUGGESTION = "blocking", "suggestion"


class _Findings:
    def __init__(self, requirement: dict, criterion: dict | None):
        self.requirement, self.criterion = requirement, criterion
        self.items: list[dict] = []
        self.counts: dict[str, int] = {}

    def add(self, code: str, message: str, *, severity: str = BLOCKING, rows: list[str] | None = None,
            witness: dict | None = None, **extra: Any) -> None:
        self.counts[code] = self.counts.get(code, 0) + 1
        if self.counts[code] > REPORT_CAP:
            return
        rows = rows or []
        sources = {r["id"]: r.get("source") for r in (self.criterion or {}).get("rows", [])}
        self.items.append({
            "code": code, "severity": severity, "requirement": self.requirement["id"],
            "criterion": self.criterion["id"] if self.criterion else None, "rows": rows,
            "sources": [s for r in rows for s in (sources.get(r) or [])], "witness": witness, "message": message, **extra,
        })

    def finish(self) -> list[dict]:
        for code, count in self.counts.items():
            if count > REPORT_CAP:
                self.items.append({
                    "code": code, "severity": BLOCKING, "requirement": self.requirement["id"],
                    "criterion": self.criterion["id"] if self.criterion else None, "rows": [], "sources": [],
                    "witness": None, "message": f"{count - REPORT_CAP} more {code} findings are not listed ({count} in total).",
                })
        return self.items


def analyze(requirements: list[dict]) -> dict:
    findings: list[dict] = []
    for requirement in requirements:
        findings += language.check(requirement)
        out = _Findings(requirement, None)
        if not requirement["priority"]:
            out.add("MISSING_PRIORITY", "The requirement has no priority. Add critical, high, medium or low to the source.")
        if not requirement["criteria"]:
            out.add("MISSING_OUTCOME", "The requirement has no acceptance criterion.")
        findings += out.finish()
    complete = True
    for requirement, criterion in criteria_of(requirements):
        found, finished = analyze_criterion(requirement, criterion)
        findings += found
        complete = complete and finished
    blocking = sum(f["severity"] == BLOCKING for f in findings)
    return {"schema_version": 1, "complete": complete, "blocking": blocking,
            "suggestions": len(findings) - blocking, "findings": findings}


def analyze_criterion(requirement: dict, criterion: dict) -> tuple[list[dict], bool]:
    out = _Findings(requirement, criterion)
    if criterion["kind"] == "unresolved":
        out.add("UNRESOLVED_CRITERION", "The criterion has text but no decision table. Add a table or mark it manual.")
        return out.finish(), True
    if criterion["kind"] == "manual":
        return [], True
    if not criterion["unit"]:
        out.add("MISSING_UNIT", "The table declares no unit. State one, or use 'none' for unitless values.")
    complete = True
    if not criterion["rows"]:
        out.add("MISSING_OUTCOME", "The table has no rules.")
    else:
        for row in criterion["rows"]:
            for spec in criterion["inputs"]:
                condition = row["when"].get(spec["name"])
                if spec["type"] == "integer" and condition and (condition["min"] < spec["min"] or condition["max"] > spec["max"]):
                    out.add("ROW_OUTSIDE_DOMAIN", f"{row['id']} covers {spec['name']} from {condition['min']} to {condition['max']}, "
                            f"beyond the declared domain {spec['min']} to {spec['max']}.", rows=[row["id"]])
        if len(criterion["inputs"]) == 1 and criterion["inputs"][0]["type"] == "integer":
            complete = _integer_table(criterion, out)
        else:
            complete = _combination_table(criterion, out)
        _examples(criterion, out)
    return out.finish(), complete


def _integer_table(criterion: dict, out: _Findings) -> bool:
    spec = criterion["inputs"][0]
    name = spec["name"]
    spans = sorted(((r["when"][name]["min"], r["when"][name]["max"], i) for i, r in enumerate(criterion["rows"])))
    rows = criterion["rows"]
    cursor = spec["min"]
    active: list[tuple[int, int]] = []  # (end, row index)
    pairs = 0
    for low, high, index in spans:
        if low > cursor and cursor <= spec["max"]:
            _gap(out, name, cursor, min(low - 1, spec["max"]))
        cursor = max(cursor, high + 1)
        while active and active[0][0] < low:
            heapq.heappop(active)
        for end, other in active:
            pairs += 1
            if pairs > PAIR_CAP:
                _too_many_pairs(out)
                return False
            _overlap(out, rows[other], rows[index], {name: (low, min(end, high))}, {})
        heapq.heappush(active, (high, index))
    if cursor <= spec["max"]:
        _gap(out, name, cursor, spec["max"])
    return True


def _too_many_pairs(out: _Findings) -> None:
    out.add("ANALYSIS_INCOMPLETE", f"More than {PAIR_CAP} row pairs overlap. Correct the listed overlaps and analyze again.")


def _gap(out: _Findings, name: str, low: int, high: int) -> None:
    span = f"{low}" if low == high else f"{low} through {high}"
    out.add("GAP", f"No rule covers {name} = {span}.", witness={name: low}, range={"input": name, "min": low, "max": high})


def _overlap(out: _Findings, first: dict, second: dict, spans: dict[str, tuple[int, int]], fixed: dict) -> bool:
    witness = _difference(first["expected"], second["expected"], spans, fixed)
    pair = sorted([first["id"], second["id"]])
    region = " and ".join([f"{n} = {lo}" if lo == hi else f"{n} from {lo} to {hi}" for n, (lo, hi) in spans.items()]
                          + [f"{n} = {v}" for n, v in fixed.items()])
    if witness is None:
        sample = {n: lo for n, (lo, _) in spans.items()} | fixed
        out.add("REDUNDANT", f"{pair[0]} and {pair[1]} give the same outcome for {region}. Remove or consolidate one.",
                rows=pair, witness=sample)
        return False
    a, b = outcome(first["expected"], witness), outcome(second["expected"], witness)
    where = ", ".join(f"{k} = {v}" for k, v in witness.items())
    out.add("CONFLICT", f"{first['id']} gives {a['value']} but {second['id']} gives {b['value']} for {where}.",
            rows=pair, witness=witness)
    return True


def _difference(a: dict, b: dict, spans: dict[str, tuple[int, int]], fixed: dict) -> dict | None:
    """Return an input where two operations differ, or None after proving that they agree everywhere.

    Every operation f satisfies f(x + 200) = f(x) + 2 * percent on each side of zero, for all rounding modes.
    Two operations that agree on 400 consecutive values of one sign therefore agree on that whole side.
    """
    if a == b:
        return None
    base = {n: lo for n, (lo, _) in spans.items()} | fixed
    if outcome(a, base) != outcome(b, base):
        return base
    # Two different inputs are independent, so probing one at a time from the base still finds any difference.
    for name in sorted(n for n in {a.get("of"), b.get("of")} if n in spans):
        for value in _samples(*spans[name]):
            probe = base | {name: value}
            if outcome(a, probe) != outcome(b, probe):
                return probe
    return None


def _samples(low: int, high: int):
    if low < 0:
        yield from range(low, min(high, -1, low + 399) + 1)
    if high >= 0:
        start = max(low, 0)
        yield from range(start, min(high, start + 399) + 1)


def cells(criterion: dict) -> tuple[list[list[Any]], int]:
    """Split each input into categories. Integer categories are (low, high) spans between sorted boundaries."""
    axes: list[list[Any]] = []
    total = 1
    for spec in criterion["inputs"]:
        if spec["type"] == "integer":
            cuts = {spec["min"], spec["max"] + 1}
            for row in criterion["rows"]:
                condition = row["when"].get(spec["name"])
                if condition:
                    cuts.update(c for c in (condition["min"], condition["max"] + 1) if spec["min"] < c <= spec["max"])
            ordered = sorted(cuts)
            axes.append([(a, b - 1) for a, b in zip(ordered, ordered[1:])])
        else:
            axes.append(domain_values(spec))
        total *= len(axes[-1])
    return axes, total


def covering(criterion: dict, axes: list[list[Any]]):
    """Yield (cell, matching row indexes) for each combination, using one bit mask per category."""
    everything = (1 << len(criterion["rows"])) - 1
    masks = []
    for spec, axis in zip(criterion["inputs"], axes):
        # Rows toggle on at their first category and off after their last, which keeps this linear.
        toggles = [0] * (len(axis) + 1)
        integer = spec["type"] == "integer"
        starts = [c[0] for c in axis] if integer else []
        position = {} if integer else {v: i for i, v in enumerate(axis)}
        for i, row in enumerate(criterion["rows"]):
            condition = row["when"].get(spec["name"])
            if condition is None:
                spans = [(0, len(axis))]
            elif integer:
                spans = [(bisect.bisect_left(starts, condition["min"]), bisect.bisect_right(starts, condition["max"]))]
            else:
                spans = [(position[v], position[v] + 1) for v in condition["in"]]
            for start, stop in spans:
                if start < stop:
                    toggles[start] ^= 1 << i
                    toggles[stop] ^= 1 << i
        masks.append(list(itertools.accumulate(toggles[:-1], operator.xor)))
    for picks in itertools.product(*(range(len(a)) for a in axes)):
        mask = everything
        for axis, pick in enumerate(picks):
            mask &= masks[axis][pick]
        hits = []
        while mask:
            bit = mask & -mask
            hits.append(bit.bit_length() - 1)
            mask ^= bit
        yield [axes[i][p] for i, p in enumerate(picks)], hits


def _combination_table(criterion: dict, out: _Findings) -> bool:
    axes, total = cells(criterion)
    if total > COMBINATION_CAP:
        out.add("ANALYSIS_INCOMPLETE", f"The table has {total} input combinations. The limit is {COMBINATION_CAP}. "
                "Split the criterion so that every combination can be checked.")
        return False
    names = [i["name"] for i in criterion["inputs"]]
    rows = criterion["rows"]
    seen: dict[tuple[int, int], bool] = {}
    pairs = 0
    for cell, hits in covering(criterion, axes):
        spans = {n: c for n, c in zip(names, cell) if isinstance(c, tuple)}
        fixed = {n: c for n, c in zip(names, cell) if not isinstance(c, tuple)}
        if not hits:
            witness = {n: (c[0] if isinstance(c, tuple) else c) for n, c in zip(names, cell)}
            out.add("GAP", "No rule covers " + ", ".join(f"{k} = {v}" for k, v in witness.items()) + ".", witness=witness)
        for i, j in itertools.combinations(hits, 2):
            pairs += 1
            if pairs > PAIR_CAP:
                _too_many_pairs(out)
                return False
            # One report per pair, but a conflict found later must still replace a redundancy.
            if seen.get((i, j)):
                continue
            conflict = _difference(rows[i]["expected"], rows[j]["expected"], spans, fixed) is not None
            if (i, j) in seen and not conflict:
                continue
            seen[(i, j)] = conflict
            _overlap(out, rows[i], rows[j], spans, fixed)
    return True


def _examples(criterion: dict, out: _Findings) -> None:
    approved: dict[str, tuple[str, dict]] = {}
    for example in criterion["examples"]:
        wanted = outcome(example["expected"], example["input"])
        previous = approved.setdefault(digest(example["input"]), (example["id"], wanted))
        if previous[1] != wanted:
            out.add("CONTRADICTION", f"Examples {previous[0]} and {example['id']} give different outcomes for the same input.",
                    witness=example["input"])
        if example["out_of_domain"]:
            continue
        for row in criterion["rows"]:
            if matches(row, example["input"]):
                actual = outcome(row["expected"], example["input"])
                if actual != wanted:
                    out.add("CONTRADICTION", f"Example {example['id']} expects {wanted['value']} but {row['id']} gives "
                            f"{actual['value']}.", rows=[row["id"]], witness=example["input"])


def consolidate(criterion: dict, first_id: str, second_id: str) -> dict:
    """Merge two overlapping, equivalent rows of a single integer table into the first one."""
    rows = {r["id"]: r for r in criterion["rows"]}
    if first_id == second_id or first_id not in rows or second_id not in rows:
        raise Invalid("UNKNOWN_RULE", "Name two different rules from the same criterion.", "Run 'reqverdict analyze' to list the rows.")
    first, second = rows[first_id], rows[second_id]
    if len(criterion["inputs"]) != 1:
        if not all(_covers(first["when"].get(i["name"]), second["when"].get(i["name"])) for i in criterion["inputs"]):
            raise Invalid("NOT_EQUIVALENT", f"{first_id} does not cover every input of {second_id}.", "Correct the source table instead.")
        merged = first["when"]
        spans, fixed = {}, {}
        for spec in criterion["inputs"]:
            condition = second["when"].get(spec["name"])
            if spec["type"] == "integer":
                spans[spec["name"]] = (condition["min"], condition["max"]) if condition else (spec["min"], spec["max"])
            else:
                fixed[spec["name"]] = condition["in"][0] if condition else domain_values(spec)[0]
    else:
        spec = criterion["inputs"][0]
        name = spec["name"]
        a, b = first["when"][name], second["when"][name]
        if spec["type"] == "integer":
            if max(a["min"], b["min"]) > min(a["max"], b["max"]):
                raise Invalid("NOT_OVERLAPPING", "The two rows do not overlap.", "Only overlapping equivalent rows can be consolidated.")
            merged = {name: {"min": min(a["min"], b["min"]), "max": max(a["max"], b["max"])}}
            spans, fixed = {name: (merged[name]["min"], merged[name]["max"])}, {}
        else:
            merged = {name: {"in": [v for v in domain_values(spec) if v in a["in"] or v in b["in"]]}}
            spans, fixed = {}, {name: a["in"][0]}
    if _difference(first["expected"], second["expected"], spans, fixed) is not None:
        raise Invalid("NOT_EQUIVALENT", f"{first_id} and {second_id} give different outcomes.", "Correct the source table instead.")
    out = dict(criterion)
    combined = first | {"when": merged, "source": (first.get("source") or []) + (second.get("source") or [])}
    out["rows"] = [combined if r["id"] == first_id else r for r in criterion["rows"] if r["id"] != second_id]
    return out


def _covers(outer: dict | None, inner: dict | None) -> bool:
    if outer is None:
        return True
    if inner is None:
        return False
    if "in" in outer:
        return all(v in outer["in"] for v in inner["in"])
    return outer["min"] <= inner["min"] and inner["max"] <= outer["max"]
