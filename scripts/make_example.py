"""Write the example BRD in every supported format."""

from __future__ import annotations

import csv
import json
import pathlib
import sys

from openpyxl import Workbook
from openpyxl.styles import Font

HEADER = ["requirement_id", "requirement_text", "priority", "criterion_id", "rule_id", "domain", "input_name", "lower", "upper",
          "unit", "operation"]
TEXT = "Orders above USD 100.00 receive a 10 percent discount."
DISCOUNTS = [
    ["BR-004", TEXT, "critical", "AC-01", "R-01", "0..1000000", "amount_cents", 0, 10000, "USD_cent", 0],
    ["BR-004", TEXT, "critical", "AC-01", "R-02", "0..1000000", "amount_cents", 10001, 1000000, "USD_cent",
     "floor(amount_cents × 10 / 100)"],
]
SHIP = "Gold customers ship free. Other customers pay USD 5.00, or USD 15.00 for express delivery."
TIERS = "GOLD|SILVER|BRONZE"
SHIPPING = [
    ["BR-005", SHIP, "high", "AC-01", "R-01", TIERS, "tier", "GOLD", None, "USD_cent", 0],
    ["BR-005", SHIP, "high", "AC-01", "R-02", TIERS, "tier", "SILVER|BRONZE", None, "USD_cent", 500],
    ["BR-005", SHIP, "high", "AC-01", "R-02", "boolean", "express", False, None, "USD_cent", 500],
    ["BR-005", SHIP, "high", "AC-01", "R-03", TIERS, "tier", "SILVER|BRONZE", None, "USD_cent", 1500],
    ["BR-005", SHIP, "high", "AC-01", "R-03", "boolean", "express", True, None, "USD_cent", 1500],
]


def write(folder: pathlib.Path) -> None:
    book = Workbook()
    book.remove(book.active)
    for title, rows in (("Discounts", DISCOUNTS), ("Shipping", SHIPPING)):
        sheet = book.create_sheet(title)
        sheet.append(HEADER)
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        for row in rows:
            sheet.append(row)
        sheet.freeze_panes = "A2"
        for letter, width in zip("ABCDEFGHIJK", (15, 60, 10, 13, 9, 20, 14, 14, 10, 10, 32)):
            sheet.column_dimensions[letter].width = width
    book.save(folder / "BRD.xlsx")

    with (folder / "BRD.csv").open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle, lineterminator="\n").writerows([HEADER, *DISCOUNTS])

    columns = HEADER[3:]
    table = ["| " + " | ".join(columns) + " |", "|" + " --- |" * len(columns)]
    table += ["| " + " | ".join(str(v) for v in row[3:]) + " |" for row in DISCOUNTS]
    (folder / "BRD.md").write_text(
        "# Pricing BRD\n\nThis introduction is not a requirement, so it is imported as unapproved text.\n\n"
        f"## BR-004\n\nPriority: critical\n\n{TEXT}\n\n" + "\n".join(table) + "\n", encoding="utf-8", newline="\n")

    (folder / "BRD.json").write_text(json.dumps({
        "schema_version": 1, "id": "BR-004", "revision": 1, "priority": "critical", "text": TEXT,
        "criteria": [{
            "id": "AC-01", "kind": "table",
            "input": {"name": "amount_cents", "type": "integer", "min": 0, "max": 1000000}, "unit": "USD_cent",
            "rows": [
                {"id": "R-01", "min": 0, "max": 10000, "expected": {"constant": 0}},
                {"id": "R-02", "min": 10001, "max": 1000000, "expected": {"percent": 10, "round": "floor"}},
            ],
        }],
    }, indent=2) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    write(pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else pathlib.Path(__file__).parents[1] / "examples" / "discount")
