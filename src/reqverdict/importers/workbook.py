"""XLSX import. The package is inspected before any worksheet is parsed, and formulas are never evaluated (IN-06)."""

from __future__ import annotations

import io
import re
import zipfile

import openpyxl
from openpyxl.utils import get_column_letter

from ..core.errors import Invalid
from .staging import MAX_EXPANDED, Staged
from .tabular import DECISION_FIELDS, ColumnLookup, TableBuilder

_BLOCKED_PARTS = (
    ("vbaproject.bin", "MACROS_REJECTED", "The workbook contains macros."),
    ("xl/macrosheets/", "MACROS_REJECTED", "The workbook contains macro sheets."),
    ("xl/externallinks/", "EXTERNAL_REFERENCE", "The workbook links to other workbooks."),
    ("xl/connections.xml", "EXTERNAL_REFERENCE", "The workbook has data connections."),
    ("xl/querytables/", "EXTERNAL_REFERENCE", "The workbook has external queries."),
    ("xl/embeddings/", "EXTERNAL_REFERENCE", "The workbook embeds other files."),
    ("xl/activex/", "MACROS_REJECTED", "The workbook contains ActiveX controls."),
)


def inspect(data: bytes) -> None:
    if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise Invalid("PASSWORD_PROTECTED", "The workbook is password protected or uses the legacy format.",
                      "Remove the password and save it as .xlsx.")
    try:
        package = zipfile.ZipFile(io.BytesIO(data))
        parts = package.infolist()
        if len(parts) > 5_000 or sum(p.file_size for p in parts) > MAX_EXPANDED:
            raise Invalid("INPUT_TOO_LARGE", "The workbook expands to more than 100 MiB or has too many parts.", "Split the workbook.")
        expanded = 0
        for part in parts:
            name = part.filename.lower()
            for marker, code, message in _BLOCKED_PARTS:
                if marker in name:
                    raise Invalid(code, message, "Save a plain copy without it.")
            if part.flag_bits & 1:
                raise Invalid("PASSWORD_PROTECTED", "The workbook has encrypted parts.", "Remove the password.")
            content = b""
            with package.open(part) as handle:  # Count real output. The declared sizes are attacker controlled.
                while chunk := handle.read(1 << 20):
                    expanded += len(chunk)
                    if expanded > MAX_EXPANDED:
                        raise Invalid("INPUT_TOO_LARGE", "The workbook expands to more than 100 MiB.", "Split the workbook.")
                    if name.endswith((".xml", ".rels")):
                        content += chunk
            if content:
                _inspect_xml(name, content)
    except (zipfile.BadZipFile, NotImplementedError, EOFError, RuntimeError, OSError) as exc:
        raise Invalid("MALFORMED_WORKBOOK", f"The workbook cannot be opened: {exc}.", "Save it again as .xlsx.") from None
    except Exception as exc:
        if isinstance(exc, Invalid):
            raise
        raise Invalid("MALFORMED_WORKBOOK", "The workbook is damaged.", "Save it again as .xlsx.") from None


def _inspect_xml(name: str, content: bytes) -> None:
    plain = content.replace(b"\0", b"").lower()  # Also catches UTF-16 parts.
    if b"<!doctype" in plain or b"<!entity" in plain:
        raise Invalid("UNSAFE_XML", "The workbook contains an XML document type declaration.", "Save it again as .xlsx.")
    if name.endswith(".rels"):
        for relation in re.findall(rb"<[^>]*targetmode\s*=\s*[\"']external[\"'][^>]*>", plain):
            if b"/hyperlink" not in relation:
                raise Invalid("EXTERNAL_REFERENCE", "The workbook refers to an external file.", "Save a copy without external references.")
    if name.endswith("[content_types].xml") and b"macroenabled" in plain:
        raise Invalid("MACROS_REJECTED", "The workbook is macro enabled.", "Save it as a plain .xlsx.")


def load(data: bytes):
    inspect(data)
    try:
        return openpyxl.load_workbook(io.BytesIO(data), data_only=False, keep_links=False)
    except Exception:  # openpyxl raises many types for damaged packages.
        raise Invalid("MALFORMED_WORKBOOK", "The workbook cannot be parsed.", "Open and save it again as .xlsx.") from None


def parse(data: bytes, staged: Staged, sheets: list[str] | None, lookup: ColumnLookup) -> None:
    book = load(data)
    try:
        available = [s.title for s in book.worksheets]
        if not sheets:
            if len(available) != 1:
                raise Invalid("SHEET_REQUIRED", "The workbook has several worksheets.", "Select them with --sheet: " + ", ".join(available),
                              details={"sheets": available})
            sheets = available
        unknown = [s for s in sheets if s not in available]
        if unknown:
            raise Invalid("UNKNOWN_SHEET", f"There is no worksheet named {unknown[0]!r}.", "Worksheets: " + ", ".join(available))
        staged.sheets = list(dict.fromkeys(sheets))
        for title in available:
            if title not in staged.sheets:
                staged.ignore({"sheet": title}, "worksheet not selected")
        builder = TableBuilder(staged)
        for title in staged.sheets:
            _sheet(book[title], staged, builder, lookup)
        staged.requirements = builder.build()
    finally:
        book.close()


def _sheet(sheet, staged: Staged, builder: TableBuilder, lookup: ColumnLookup) -> None:
    title = sheet.title
    if sheet.sheet_state != "visible":
        staged.warn({"sheet": title}, "HIDDEN_SHEET", "The worksheet is hidden.")
    if sheet.max_row and sheet.max_row > 1_000_000:
        raise Invalid("TOO_MANY_ROWS", f"{title} declares more than 1,000,000 rows.", "Delete the empty rows below the table.")
    merged = {(r, c) for area in sheet.merged_cells.ranges for r in range(area.min_row, min(area.max_row, area.min_row + 30_000) + 1)
              for c in range(area.min_col, min(area.max_col, area.min_col + 50) + 1) if (r, c) != (area.min_row, area.min_col)}
    hidden_columns = set()
    for dimension in sheet.column_dimensions.values():
        if dimension.hidden and dimension.min:
            hidden_columns.update(range(dimension.min, min(dimension.max or dimension.min, dimension.min + 500) + 1))
    columns: dict[str, int] | None = None
    for cells in sheet.iter_rows():
        filled = [c for c in cells if c.value is not None and str(c.value).strip()]
        if not filled:
            continue  # Empty spreadsheet rows carry no content to account for.
        row = filled[0].row
        span = f"{filled[0].column_letter}{row}:{filled[-1].column_letter}{row}"
        where = {"sheet": title, "row": row, "cells": span}
        if columns is None:
            header = [str(c.value).strip() if c.value is not None else "" for c in cells]
            columns, signature = lookup.resolve(header, sheet=title)
            staged.columns.append({"signature": signature, "sheet": title, "header": header,
                                   "map": {f: header[i] for f, i in columns.items()}})
            for field, index in columns.items():
                if index + 1 in hidden_columns:
                    staged.warn({"sheet": title}, "HIDDEN_COLUMN", f"Column {get_column_letter(index + 1)} ({field}) is hidden.")
            continue
        used = {f: cells[i] for f, i in columns.items() if i < len(cells)}
        if not any(c.value is not None and str(c.value).strip() for c in used.values()):
            staged.count_row()
            staged.ignore(where, "no mapped columns have values")
            continue
        dimension = sheet.row_dimensions.get(row)
        if dimension is not None and dimension.hidden:
            staged.warn(where, "HIDDEN_ROW", "The row is hidden in the workbook. It was read like any other row.")
        problem = None
        for field, cell in used.items():
            if cell.data_type == "f" and field in DECISION_FIELDS:
                problem = ("FORMULA_REJECTED", f"{field} contains a formula in {cell.coordinate}. Replace it with its approved value.")
            elif cell.data_type == "e":
                problem = ("CELL_ERROR", f"{field} contains the error {cell.value} in {cell.coordinate}.")
            elif (row, cell.column) in merged:
                problem = ("MERGED_CELL", f"{cell.coordinate} is part of a merged cell. Unmerge it and repeat the value.")
            if cell.hyperlink is not None:
                staged.warn(where, "HYPERLINK_IGNORED", f"The link in {cell.coordinate} was ignored.")
        if problem:
            staged.count_row()
            staged.reject(where, *problem)
            continue
        builder.add({f: c.value for f, c in used.items()}, where)
    if columns is None:
        raise Invalid("EMPTY_SHEET", f"{title} has no rows.", "Select another worksheet.")
