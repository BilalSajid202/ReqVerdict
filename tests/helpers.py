"""Shared builders. All data is synthetic."""

from __future__ import annotations

import pathlib

from openpyxl import Workbook

from reqverdict.importers import import_file
from reqverdict.rules import model

ROOT = pathlib.Path(__file__).parents[1]
EXAMPLE = ROOT / "examples" / "discount"
HEADER = ["requirement_id", "requirement_text", "priority", "criterion_id", "rule_id", "domain", "input_name", "lower", "upper",
          "unit", "operation"]
TEXT = "Orders above USD 100.00 receive a 10 percent discount."


def row(rule="R-01", low=0, high=10000, op=0, **over):
    values = dict(zip(HEADER, ["BR-004", TEXT, "critical", "AC-01", rule, "0..1000000", "amount_cents", low, high, "USD_cent", op]))
    return [(values | over)[h] for h in HEADER]


GOOD = [row(), row("R-02", 10001, 1000000, "10% floor")]


def xlsx(path: pathlib.Path, rows=GOOD, header=HEADER, sheet="Discounts", edit=None) -> pathlib.Path:
    book = Workbook()
    page = book.active
    page.title = sheet
    page.append(header)
    for item in rows:
        page.append(item)
    if edit:
        edit(book, page)
    book.save(path)
    return path


def load(path: pathlib.Path, **options):
    return import_file(path, name=path.name, **options)


def table(rows, low=0, high=1_000_000, **over):
    """A normalized one-input requirement. rows: (id, min, max, expected)."""
    criterion = {"id": "AC-01", "kind": "table", "input": {"name": "x", "type": "integer", "min": low, "max": high}, "unit": "none",
                 "rows": [{"id": i, "min": a, "max": b, "expected": e} for i, a, b, e in rows]} | over
    return requirement(criterion)


def requirement(*criteria, rid="BR-1", text="A rule.", priority="high"):
    return model.normalize_requirement({"id": rid, "revision": 1, "priority": priority, "text": text, "criteria": list(criteria)})


def codes(findings, severity="blocking"):
    return [f["code"] for f in findings if f["severity"] == severity]
