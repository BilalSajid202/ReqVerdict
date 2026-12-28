import itertools
import random
import time

import pytest

from helpers import codes, requirement, table
from reqverdict.core.errors import Incomplete, Invalid
from reqverdict.rules import analysis, cases, language
from reqverdict.rules.model import apply_percent, matches, outcome

ZERO = {"constant": 0}
TEN = {"percent": 10, "round": "floor"}


def check(req):
    return analysis.analyze_criterion(req, req["criteria"][0])


def test_clean_table():
    assert check(table([("R-01", 0, 10000, ZERO), ("R-02", 10001, 1000000, TEN)])) == ([], True)


def test_gap_at_10001_names_the_exact_witness():
    found, _ = check(table([("R-01", 0, 10000, ZERO), ("R-02", 10002, 1000000, TEN)]))
    assert codes(found) == ["GAP"] and found[0]["witness"] == {"x": 10001}


def test_overlap_at_10000_names_both_rows():
    found, _ = check(table([("R-01", 0, 10000, ZERO), ("R-02", 10000, 1000000, TEN)]))
    assert codes(found) == ["CONFLICT"] and found[0]["witness"] == {"x": 10000} and found[0]["rows"] == ["R-01", "R-02"]


def test_redundant_and_nested_rows():
    found, _ = check(table([("A", 0, 100, ZERO), ("B", 10, 20, ZERO), ("C", 30, 40, {"constant": 1})], high=100))
    assert sorted(codes(found)) == ["CONFLICT", "REDUNDANT"]


def test_row_outside_domain_and_missing_unit():
    req = table([("A", 0, 101, ZERO)], high=100)
    req["criteria"][0]["unit"] = None
    assert sorted(codes(check(req)[0])) == ["MISSING_UNIT", "ROW_OUTSIDE_DOMAIN"]


ROUNDINGS = ["floor", "ceil", "half_up", "half_even", "truncate"]


def test_rounding_matches_decimal():
    from decimal import ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal
    modes = dict(zip(ROUNDINGS, (ROUND_FLOOR, ROUND_CEILING, ROUND_HALF_UP, ROUND_HALF_EVEN, ROUND_DOWN)))
    for value, percent, (name, mode) in itertools.product(range(-260, 261), (-150, -50, -7, 0, 1, 10, 25, 50, 133), modes.items()):
        exact = int((Decimal(value) * percent / 100).quantize(Decimal(1), rounding=mode))
        assert apply_percent(value, percent, name) == exact, (value, percent, name)


def test_overlap_equivalence_against_brute_force():
    rng = random.Random(3)
    operations = [{"constant": c} for c in (-1, 0, 1, 2)] + [
        {"percent": p, "round": r, "of": "x"} for p in (-10, 0, 1, 2, 10) for r in ROUNDINGS]
    for _ in range(4000):
        a, b = rng.choice(operations), rng.choice(operations)
        low = rng.randint(-1500, 1200)
        high = low + rng.choice([0, 3, 60, 1500])
        truth = [x for x in range(low, high + 1) if outcome(a, {"x": x}) != outcome(b, {"x": x})]
        witness = analysis._difference(a, b, {"x": (low, high)}, {})
        assert (witness is not None) == bool(truth), (a, b, low, high)
        if witness:
            assert witness["x"] in truth


def test_integer_sweep_against_brute_force():
    rng = random.Random(5)
    for _ in range(500):
        rows = []
        for i in range(rng.randint(1, 5)):
            low = rng.randint(0, 30)
            rows.append((f"R{i}", low, min(30, low + rng.randint(0, 12)), {"constant": rng.randint(0, 1)}))
        found, _ = check(table(rows, high=30))
        gaps = {x for f in found if f["code"] == "GAP" for x in range(f["range"]["min"], f["range"]["max"] + 1)}
        assert gaps == {x for x in range(31) if not any(a <= x <= b for _, a, b, _ in rows)}
        pairs = {tuple(f["rows"]) for f in found if f["code"] == "CONFLICT"}
        assert pairs == {(p[0], q[0]) for p, q in itertools.combinations(rows, 2)
                         if max(p[1], q[1]) <= min(p[2], q[2]) and p[3] != q[3]}


def combo(rows, inputs):
    return requirement({"id": "AC-01", "kind": "table", "unit": "none", "inputs": inputs, "rows": rows})


TIER = {"name": "tier", "type": "enum", "values": ["G", "S", "B"]}
FAST = {"name": "fast", "type": "boolean"}


def test_combination_gap_and_conflict():
    found, complete = check(combo([
        {"id": "R1", "when": {"tier": {"in": ["G"]}}, "expected": ZERO},
        {"id": "R2", "when": {"tier": {"in": ["S", "B"]}, "fast": {"in": [True]}}, "expected": {"constant": 9}},
        {"id": "R3", "when": {"tier": {"in": ["G", "S"]}, "fast": {"in": [False]}}, "expected": {"constant": 5}},
    ], [TIER, FAST]))
    assert complete
    assert [f["witness"] for f in found if f["code"] == "GAP"] == [{"tier": "B", "fast": False}]
    assert [(f["rows"], f["witness"]) for f in found if f["code"] == "CONFLICT"] == [(["R1", "R3"], {"tier": "G", "fast": False})]


def test_mixed_integer_table_against_brute_force():
    rng = random.Random(11)
    number = {"name": "n", "type": "integer", "min": 0, "max": 9}
    for _ in range(300):
        rows = []
        for i in range(rng.randint(1, 5)):
            when = {}
            if rng.random() < 0.8:
                low = rng.randint(0, 9)
                when["n"] = {"min": low, "max": rng.randint(low, 9)}
            if rng.random() < 0.7:
                when["fast"] = {"in": [rng.random() < 0.5]}
            rows.append({"id": f"R{i}", "when": when, "expected": {"constant": rng.randint(0, 1)}})
        req = combo(rows, [number, FAST])
        found, _ = check(req)
        norm = req["criteria"][0]["rows"]
        points = [{"n": n, "fast": f} for n in range(10) for f in (False, True)]
        covered = {str(p) for p in points if any(matches(r, p) for r in norm)}
        assert ("GAP" in codes(found)) == (len(covered) < len(points))
        truth = {(a["id"], b["id"]) for a, b in itertools.combinations(norm, 2) if a["expected"] != b["expected"]
                 and any(matches(a, p) and matches(b, p) for p in points)}
        assert {tuple(f["rows"]) for f in found if f["code"] == "CONFLICT"} == truth


def test_combination_cap_is_incomplete_not_sampled():
    big = [{"name": n, "type": "enum", "values": [str(i) for i in range(101)]} for n in "ab"]
    req = combo([{"id": "R1", "when": {}, "expected": ZERO}], big)
    found, complete = check(req)
    assert not complete and codes(found) == ["ANALYSIS_INCOMPLETE"]
    with pytest.raises(Incomplete):
        cases.generate([req])


def test_pathological_overlap_finishes():
    started = time.perf_counter()
    found, complete = check(table([(f"R{i}", 0, 100, {"constant": i}) for i in range(5000)], high=100))
    assert not complete and "ANALYSIS_INCOMPLETE" in codes(found) and time.perf_counter() - started < 5


def test_language_suggestions():
    def of(text):
        return [f["code"] for f in language.check(requirement({"id": "A", "kind": "manual", "text": "x"}, text=text))]
    assert of("Large orders ship promptly.") == ["AMBIGUOUS_TERM"]
    assert "UNCLEAR_INCLUSIVITY" in of("Orders between USD 5 and USD 10 are charged.")
    assert "UNCLEAR_INCLUSIVITY" not in of("Orders between USD 5 and USD 10 inclusive are charged.")
    assert "UNSPECIFIED_UNIT" in of("Reject more than 30.")


def test_threshold_in_text_is_compared_with_the_table():
    good = table([("A", 0, 10000, ZERO), ("B", 10001, 1000000, TEN)])
    good["text"] = "Orders above USD 100.00 receive a 10 percent discount."
    assert language.check(good) == []
    good["text"] = "Orders above USD 150.00 receive a 10 percent discount."
    assert [f["code"] for f in language.check(good)] == ["POSSIBLE_THRESHOLD_MISMATCH"]


def test_cases_cover_the_worked_scenario():
    generated = cases.generate([table([("R-01", 0, 10000, ZERO), ("R-02", 10001, 1000000, TEN)])])
    values = {c["input"]["x"]: c["expected"]["value"] for c in generated}
    assert {0, 1, 9999, 10000, 10001, 10002, 999999, 1000000} <= set(values)
    assert values[10000] == 0 and values[10001] == 1000 and values[1000000] == 100000
    assert generated == cases.generate([table([("R-02", 10001, 1000000, TEN), ("R-01", 0, 10000, ZERO)])])


def test_examples_merge_with_generated_cases_and_contradictions_block():
    rows = [("R-01", 0, 100, ZERO)]
    good = table(rows, high=100, examples=[{"id": "E1", "input": {"x": 0}, "expected": ZERO},
                                           {"id": "E2", "input": {"x": -1}, "expected": {"raises": "ValueError"}, "out_of_domain": True}])
    generated = cases.generate([good])
    assert [c for c in generated if c["input"] == {"x": 0}][0]["examples"] == ["E1"]
    assert [c for c in generated if c["input"] == {"x": -1}][0]["expected"] == {"type": "raises", "value": "ValueError"}
    bad = table(rows, high=100, examples=[{"id": "E1", "input": {"x": 0}, "expected": {"constant": 1}}])
    assert codes(check(bad)[0]) == ["CONTRADICTION"]


def test_combination_cases_reach_every_cell():
    req = combo([{"id": "R1", "when": {"tier": {"in": ["G"]}}, "expected": ZERO},
                 {"id": "R2", "when": {"tier": {"in": ["S", "B"]}}, "expected": {"constant": 1}}], [TIER, FAST])
    assert len(cases.generate([req])) == 6


@pytest.mark.parametrize("over, code", [
    ({"expected": {"raises": "Exception"}}, "INVALID_RULE"), ({"expected": {"enum": "X"}}, "INVALID_RULE"), ({"min": 5, "max": 1}, "INVALID_RULE"),
])
def test_unsafe_rules_are_refused(over, code):
    with pytest.raises(Invalid) as caught:
        requirement({"id": "A", "kind": "table", "input": {"name": "x", "type": "integer", "min": 0, "max": 9}, "unit": "none",
                     "rows": [{"id": "R", "min": 0, "max": 9, "expected": ZERO} | over]})
    assert caught.value.code == code


def test_consolidate():
    req = table([("A", 0, 60, ZERO), ("B", 50, 100, ZERO)], high=100)
    fixed = analysis.consolidate(req["criteria"][0], "A", "B")
    assert analysis.analyze_criterion(req, fixed) == ([], True)
    bad = table([("A", 0, 60, ZERO), ("B", 50, 100, {"constant": 1})], high=100)
    with pytest.raises(Invalid):
        analysis.consolidate(bad["criteria"][0], "A", "B")
