"""Five renderings of the same tables. No format contains active content (EV-06, OP-02)."""

from __future__ import annotations

import csv
import html
import io

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from ..core.canonical import pretty
from ..core.text import plain, spreadsheet_safe

FORMATS = {"xlsx": ".xlsx", "csv": ".csv", "json": ".json", "markdown": ".md", "html": ".html"}


def render(kind: str, tables: dict, evaluation: dict) -> bytes:
    return {"xlsx": _xlsx, "csv": _csv, "json": _json, "markdown": _markdown, "html": _html}[kind](tables, evaluation)


def _json(tables: dict, evaluation: dict) -> bytes:
    head = {k: evaluation[k] for k in ("operation", "scope", "verdict", "baseline", "generated_utc", "applicable", "verified", "failed", "unresolved", "codes",
                                       "critical_failures", "metrics", "identity")}
    body = {name.lower(): [dict(zip((_key(h) for h in header), row)) for row in rows] for name, (header, rows) in tables.items() if name != "Summary"}
    return pretty({"schema_version": 1, "kind": "rtm", **head, **body}).encode()


def _key(title: str) -> str:
    return title.lower().replace("(utc)", "utc").replace(" ", "_")


def _csv(tables: dict, evaluation: dict) -> bytes:
    """One file: every table in turn, with its name in the first column."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    for name, (header, rows) in tables.items():
        writer.writerow(["table", *header])
        writer.writerows([name, *(spreadsheet_safe(v) for v in row)] for row in rows)
        writer.writerow([])
    return ("\ufeff" + out.getvalue()).encode()  # Excel needs the mark to read UTF-8.


def _xlsx(tables: dict, evaluation: dict) -> bytes:
    book = Workbook(write_only=True)  # Streams rows, so a large matrix stays fast.
    fills = {"FAILED": "F8D7DA", "VERIFIED": "D4EDDA", "PASSED": "D4EDDA", "fail": "F8D7DA"}
    for name, (header, rows) in tables.items():
        sheet = book.create_sheet(name)
        sheet.freeze_panes = "A2"
        for column, title in enumerate(header, 1):
            longest = max([len(title), *(len(str(r[column - 1])) for r in rows[:200])])
            sheet.column_dimensions[get_column_letter(column)].width = min(60, longest + 3)

        def style(**options) -> object:
            """A finished cell style. Setting each property on every cell would dominate the export time."""
            cell = WriteOnlyCell(sheet)
            for key, value in options.items():
                setattr(cell, key, value)
            return cell._style
        short, long = Alignment(vertical="top"), Alignment(vertical="top", wrap_text=True)
        styles = {None: style(alignment=short), "long": style(alignment=long), "head": style(font=Font(bold=True), alignment=short)}
        styles |= {word: style(alignment=short, fill=PatternFill("solid", fgColor=color)) for word, color in fills.items()}

        def cell(value: object, kind: str | None = None) -> object:
            safe = spreadsheet_safe(value)
            if not isinstance(safe, str):
                return safe
            out = WriteOnlyCell(sheet, safe)
            out.data_type = "s"  # Text stays text, even when it looks like a formula or a number.
            out._style = styles[kind or (safe if safe in fills else "long" if len(safe) > 40 else None)]
            return out
        sheet.append([cell(title, "head") for title in header])
        for row in rows:
            sheet.append([cell(value) for value in row])
        if rows:
            sheet.auto_filter.ref = f"A1:{get_column_letter(len(header))}{len(rows) + 1}"
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _markdown(tables: dict, evaluation: dict) -> bytes:
    def cell(value: object) -> str:
        text = html.escape(plain(value), quote=False)
        for mark in "\\`*_[]|":
            text = text.replace(mark, "\\" + mark)
        return " ".join(text.split())
    out = [f"# Requirements traceability matrix: {evaluation['verdict']}", ""]
    for name, (header, rows) in tables.items():
        out += [f"## {name}", ""]
        if rows:
            out += ["| " + " | ".join(header) + " |", "|" + " --- |" * len(header)]
            out += ["| " + " | ".join(cell(v) for v in row) + " |" for row in rows]
        else:
            out.append("None.")
        out.append("")
    return "\n".join(out).encode()


_STYLE = """body{font:16px/1.5 system-ui,sans-serif;margin:2rem;color:#1b1b1b;background:#fff}table{border-collapse:collapse;margin:0 0 2rem}
caption{text-align:left;font-weight:600;font-size:1.25rem;padding:.5rem 0}th,td{border:1px solid #767676;padding:.35rem .6rem;text-align:left;vertical-align:top;
overflow-wrap:anywhere;max-width:28rem}thead th{background:#ececec}.scroll{overflow-x:auto}"""


def _html(tables: dict, evaluation: dict) -> bytes:
    def cell(value: object) -> str:
        return html.escape(plain(value))
    out = ["<!DOCTYPE html>", '<html lang="en"><head><meta charset="utf-8">',
           "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'\">",
           '<meta name="viewport" content="width=device-width">', f"<title>ReqVerdict: {cell(evaluation['verdict'])}</title><style>{_STYLE}</style></head><body>",
           f"<h1>Requirements traceability matrix: {cell(evaluation['verdict'])}</h1>"]
    for name, (header, rows) in tables.items():
        if not rows:
            out.append(f"<h2>{name}</h2><p>None.</p>")
            continue
        out.append(f'<div class="scroll" tabindex="0" role="region" aria-label="{name}"><table><caption>{name}</caption><thead><tr>'
                   + "".join(f'<th scope="col">{cell(h)}</th>' for h in header) + "</tr></thead><tbody>")
        for row in rows:
            out.append("<tr>" + f'<th scope="row">{cell(row[0])}</th>' + "".join(f"<td>{cell(v)}</td>" for v in row[1:]) + "</tr>")
        out.append("</tbody></table></div>")
    return "\n".join([*out, "</body></html>\n"]).encode()
