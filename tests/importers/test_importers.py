import datetime as dt
import io
import zipfile

import pytest

from helpers import EXAMPLE, GOOD, HEADER, TEXT, load, row, xlsx
from reqverdict.core.errors import Invalid
from reqverdict.importers.tabular import Reject, parse_operation
from reqverdict.rules import cases, model


def fails(code, path, **options):
    with pytest.raises(Invalid) as caught:
        load(path, **options)
    assert caught.value.code == code, caught.value.message


def test_equivalent_sources_give_identical_cases():
    staged = {k: load(EXAMPLE / f"BRD.{k}", **({"sheets": ["Discounts"]} if k == "xlsx" else {})) for k in ("xlsx", "csv", "md", "json")}
    meanings = {k: model.meaning_digest(s.requirements[0]) for k, s in staged.items()}
    assert len(set(meanings.values())) == 1, meanings
    generated = {k: cases.generate(s.requirements) for k, s in staged.items()}
    assert all(g == generated["json"] for g in generated.values())
    first = staged["xlsx"].requirements[0]["criteria"][0]["rows"][1]["source"][0]
    assert (first["sheet"], first["row"]) == ("Discounts", 3)
    assert staged["csv"].accepted == 2 and staged["md"].unresolved[0]["where"]["line"] == 1
    assert {"sheet": "Shipping"} in [i["where"] for i in staged["xlsx"].ignored]


def test_source_is_untouched(tmp_path):
    path = xlsx(tmp_path / "a.xlsx")
    before = path.read_bytes()
    load(path)
    assert path.read_bytes() == before


def test_sheet_must_be_chosen_when_there_are_several():
    fails("SHEET_REQUIRED", EXAMPLE / "BRD.xlsx")
    fails("UNKNOWN_SHEET", EXAMPLE / "BRD.xlsx", sheets=["Nope"])


def test_columns_must_be_mapped(tmp_path):
    header = ["Requirement", *HEADER[1:]]
    path = xlsx(tmp_path / "a.xlsx", header=header)
    fails("HEADER_UNMAPPED", path)
    assert load(path, columns={"requirement_id": "requirement"}).accepted == 2
    fails("DUPLICATE_HEADER", xlsx(tmp_path / "b.xlsx", header=["unit", *HEADER[1:]]))


@pytest.mark.parametrize("bad, code", [
    (row(lower="=1+1"), "FORMULA_REJECTED"), (row(operation="=A1"), "FORMULA_REJECTED"), (row(unit=None), "MISSING_UNIT"),
    (row(lower=dt.datetime(2024, 2, 1)), "AMBIGUOUS_DATE"), (row(lower="01/02/2024"), "AMBIGUOUS_DATE"), (row(lower=0.5), "INVALID_NUMBER"),
    (row(operation="10%"), "MISSING_ROUNDING"), (row(operation=0.1), "AMBIGUOUS_NUMBER"), (row(operation="__import__('os')"), "UNSUPPORTED_OPERATION"),
    (row(lower=9, upper=3), "INVALID_BOUNDS"), (row(priority="urgent"), "INVALID_PRIORITY"), (row(requirement_id="4"), "INVALID_ID"),
    (row(lower=True), "INVALID_NUMBER"), (row(upper=2**60), "INVALID_NUMBER"), (row(operation=None), "MISSING_OUTCOME"),
    (row(operation="raises Exception"), "INVALID_RULE"),
])
def test_bad_rows_are_rejected_with_a_reason(tmp_path, bad, code):
    staged = load(xlsx(tmp_path / "a.xlsx", [bad]))
    assert [r["code"] for r in staged.rejected] == [code]
    assert staged.accepted == 0 and staged.rejected[0]["where"]["row"] == 2


def test_duplicates_and_conflicting_metadata(tmp_path):
    staged = load(xlsx(tmp_path / "a.xlsx", [*GOOD, row(), row("R-03", requirement_text="Other"), row("R-04", unit="EUR"),
                                             row("R-05", domain="0..5")]))
    assert [r["code"] for r in staged.rejected] == ["DUPLICATE_ID"] + ["CONFLICTING_METADATA"] * 3
    assert staged.accepted == 2


def test_hidden_rows_merged_cells_and_links_are_reported(tmp_path):
    def edit(book, page):
        page.row_dimensions[2].hidden = True
        page["B3"].hyperlink = "https://example.invalid/x"
    staged = load(xlsx(tmp_path / "a.xlsx", edit=edit))
    assert {w["code"] for w in staged.warnings} == {"HIDDEN_ROW", "HYPERLINK_IGNORED"} and staged.accepted == 2
    merged = load(xlsx(tmp_path / "b.xlsx", edit=lambda b, p: p.merge_cells("A2:A3")))
    assert "MERGED_CELL" in [r["code"] for r in merged.rejected] or merged.rejected[0]["code"] == "MISSING_FIELD"


def _repack(path, name, content=b"<x/>", replace=None):
    source = zipfile.ZipFile(path)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            data = source.read(item)
            target.writestr(item, replace(item.filename, data) if replace else data)
        if name:
            target.writestr(name, content)
    source.close()
    path.write_bytes(out.getvalue())
    return path


def test_unsafe_workbooks_are_refused(tmp_path):
    def made():
        return xlsx(tmp_path / "a.xlsx")
    fails("MACROS_REJECTED", _repack(made(), "xl/vbaProject.bin"))
    fails("EXTERNAL_REFERENCE", _repack(made(), "xl/externalLinks/externalLink1.xml"))
    fails("EXTERNAL_REFERENCE", _repack(made(), "xl/connections.xml"))
    fails("UNSAFE_XML", _repack(made(), "xl/evil.xml", b'<!DOCTYPE a [<!ENTITY b "c">]><a/>'))
    fails("UNSAFE_XML", _repack(made(), "xl/evil.xml", '<!DOCTYPE a><a/>'.encode("utf-16")))
    fails("EXTERNAL_REFERENCE", _repack(made(), "xl/_rels/z.xml.rels", b'<R><Relationship Type="x/oleObject" TargetMode="External"/></R>'))
    fails("INPUT_TOO_LARGE", _repack(made(), "xl/pad.xml", b" " * (101 * 1024 * 1024)))
    path = tmp_path / "p.xlsx"
    path.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 600)
    fails("PASSWORD_PROTECTED", path)
    path.write_bytes(b"not a zip")
    fails("MALFORMED_WORKBOOK", path)
    path.write_bytes(b"0" * (25 * 1024 * 1024 + 1))
    fails("INPUT_TOO_LARGE", path)
    (tmp_path / "m.xlsm").write_bytes(b"")
    fails("UNSUPPORTED_FORMAT", tmp_path / "m.xlsm")


def csv_file(tmp_path, text, encoding="utf-8"):
    path = tmp_path / "a.csv"
    path.write_bytes(text.encode(encoding))
    return path


def test_csv_errors(tmp_path):
    header = ",".join(HEADER) + "\n"
    fails("MALFORMED_ENCODING", csv_file(tmp_path, header + "BR-1,caf\u00e9", "latin-1"))
    fails("MALFORMED_CSV", csv_file(tmp_path, header + '"BR-1'))
    staged = load(csv_file(tmp_path, header + "BR-1,x\n\n" + ",".join(str(v) for v in GOOD[0]) + "\n", "utf-8-sig"))
    assert [r["code"] for r in staged.rejected] == ["WRONG_COLUMN_COUNT"] and staged.accepted == 1 and len(staged.ignored) == 1
    fails("TOO_MANY_ROWS", csv_file(tmp_path, header + "x\n" * 25_001))


def markdown_file(tmp_path, text):
    path = tmp_path / "a.md"
    path.write_text(text, encoding="utf-8")
    return path


def test_markdown_never_invents_behavior(tmp_path):
    staged = load(markdown_file(tmp_path, f"""# Doc
Loose prose.

## BR-010 Refunds
{TEXT}

Acceptance criteria:
- AC-01: Refunds are fast
- AC-02 (manual): Reviewed by finance
- something without an ID

```
## BR-999 not a requirement
```

## Unrelated
More prose.
"""))
    (item,) = staged.requirements
    assert (item["id"], item["title"], item["priority"]) == ("BR-010", "Refunds", None)
    assert [(c["id"], c["kind"]) for c in item["criteria"]] == [("AC-01", "unresolved"), ("AC-02", "manual")]
    prose = "\n".join(u["text"] for u in staged.unresolved)
    assert all(t in prose for t in ("Loose prose.", "something without an ID", "BR-999", "More prose."))


def test_multi_input_rows_combine():
    staged = load(EXAMPLE / "BRD.xlsx", sheets=["Shipping"])
    criterion = staged.requirements[0]["criteria"][0]
    assert [i["name"] for i in criterion["inputs"]] == ["tier", "express"]
    assert criterion["rows"][1]["when"] == {"tier": {"in": ["SILVER", "BRONZE"]}, "express": {"in": [False]}}
    assert len(cases.generate(staged.requirements)) == 6


@pytest.mark.parametrize("text, expected", [
    ("floor(amount × 10 / 100)", {"percent": 10, "round": "floor", "of": "amount"}), ("10% floor", {"percent": 10, "round": "floor"}),
    ("5 percent of x round half_up", {"percent": 5, "round": "half_up", "of": "x"}), ("enum GOLD", {"enum": "GOLD"}), ("-5", {"constant": -5}),
    ("raises pkg.BadInput", {"raises": "pkg.BadInput"}), ("decimal 1.50", {"decimal": "1.50"}), ("TRUE", {"constant": True}),
])
def test_operation_grammar(text, expected):
    assert parse_operation(text, "x") == expected


def test_operation_never_evaluates():
    for text in ("1+1", "exec('x')", "lambda: 0", "floor(x*10/0)", "x"):
        with pytest.raises(Reject):
            parse_operation(text, "x")
