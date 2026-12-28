"""Local importers. Each one stages a preview and never changes or executes its source."""

from __future__ import annotations

import pathlib

from ..core.canonical import digest_bytes, iso
from ..core.errors import Invalid
from . import json_doc, markdown, tabular, workbook
from .staging import MAX_BYTES, Staged

IMPORTER_VERSION = "1"
FORMATS = {".xlsx": "xlsx", ".csv": "csv", ".md": "markdown", ".markdown": "markdown", ".json": "json"}


def read_source(path: pathlib.Path) -> bytes:
    if not path.is_file():
        raise Invalid("FILE_NOT_FOUND", f"{path.name} is not a readable file.", "Check the path.")
    with path.open("rb") as handle:  # One bounded read, so the digest and the parsed bytes always agree.
        data = handle.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise Invalid("INPUT_TOO_LARGE", f"{path.name} is larger than 25 MiB.", "Split the document into smaller files.")
    return data


def import_file(path: pathlib.Path, *, name: str, sheets: list[str] | None = None, columns: dict[str, str] | None = None,
                saved_columns=None) -> Staged:
    """Parse one file. `name` is the label to record. `saved_columns(signature, sheet)` returns a remembered mapping."""
    kind = FORMATS.get(path.suffix.lower())
    if kind is None:
        hint = "Save macro-enabled or legacy workbooks as .xlsx." if path.suffix.lower() in (".xls", ".xlsm", ".xlsb") else \
            "Use an XLSX, CSV, Markdown or JSON file."
        raise Invalid("UNSUPPORTED_FORMAT", f"{path.suffix or 'A file without an extension'} is not supported.", hint)
    if sheets and kind != "xlsx":
        raise Invalid("NO_WORKSHEETS", "Only XLSX files have worksheets.", "Remove --sheet.")
    data = read_source(path)
    staged = Staged(source={
        "file": name, "format": kind, "digest": digest_bytes(data), "imported_utc": iso(), "importer": IMPORTER_VERSION,
    })
    lookup = tabular.ColumnLookup(columns or {}, saved_columns or (lambda signature, sheet: None))
    if kind == "xlsx":
        workbook.parse(data, staged, sheets, lookup)
    elif kind == "csv":
        tabular.parse_csv(data, staged, lookup)
    elif kind == "markdown":
        markdown.parse(data, staged, lookup)
    else:
        json_doc.parse(data, staged)
    staged.finish()
    return staged
