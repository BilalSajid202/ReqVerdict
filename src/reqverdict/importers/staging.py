"""The staged result of an import: every source row is accepted, rejected or ignored with a reason."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..core.errors import Invalid

MAX_BYTES = 25 * 1024 * 1024
MAX_EXPANDED = 100 * 1024 * 1024
MAX_ROWS = 25_000


@dataclass
class Staged:
    source: dict
    accepted: int = 0
    rejected: list[dict] = field(default_factory=list)
    ignored: list[dict] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)
    unresolved: list[dict] = field(default_factory=list)
    requirements: list[dict] = field(default_factory=list)
    columns: list[dict] = field(default_factory=list)
    sheets: list[str] | None = None
    rows_seen: int = 0

    def count_row(self) -> None:
        self.rows_seen += 1
        if self.rows_seen > MAX_ROWS:
            raise Invalid("TOO_MANY_ROWS", f"The import has more than {MAX_ROWS} rows.", "Split the document into smaller files.")

    def reject(self, where: dict, code: str, message: str) -> None:
        self.rejected.append({"where": where, "code": code, "message": message})

    def ignore(self, where: dict, reason: str) -> None:
        self.ignored.append({"where": where, "reason": reason})

    def warn(self, where: dict, code: str, message: str) -> None:
        self.warnings.append({"where": where, "code": code, "message": message})

    def finish(self) -> None:
        for requirement in self.requirements:
            requirement["source"] = self.source | {"locations": requirement["source"]}
        if not (self.requirements or self.rejected or self.unresolved):
            raise Invalid("EMPTY_IMPORT", "The document contains no requirements.", "Check the selected file and worksheet.")

    def summary(self) -> dict:
        return {"source": self.source, "sheets": self.sheets, "accepted": self.accepted, "rejected": self.rejected,
                "ignored": self.ignored, "warnings": self.warnings, "unresolved": self.unresolved,
                "requirements": len(self.requirements), "columns": self.columns}


def where_text(where: dict | None) -> str:
    """Spreadsheet-style location such as Discounts!3, or 'line 12'."""
    if not where:
        return "location unknown"
    if "sheet" in where:
        return f"{where['sheet']}!{where['row']}" if "row" in where else where["sheet"]
    if "line" in where:
        end = where.get("end_line", where["line"])
        return f"line {where['line']}" if end == where["line"] else f"lines {where['line']}-{end}"
    return where.get("pointer") or "location unknown"
