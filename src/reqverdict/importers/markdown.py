"""Markdown requirements: '## BR-004 Title' headings, acceptance lists and pipe tables (IN-03)."""

from __future__ import annotations

import re

from ..core.errors import Invalid
from ..rules import model
from .staging import Staged
from .tabular import ColumnLookup, TableBuilder

_HEADING = re.compile(r"(#{1,6})\s+(.*?)\s*#*\s*")
_REQUIREMENT = re.compile(r"([A-Z][A-Z0-9_]*(?:-[A-Z0-9_]+)*-\d+)\b[:.\s-]*(.*)")
_PRIORITY = re.compile(r"[-*]?\s*\**priority\**\s*:\s*\**\s*(\w+)\s*\**\s*", re.I)
_LIST_NAME = re.compile(r"\**acceptance(?: criteria)?\**\s*:?\s*\**", re.I)
_ITEM = re.compile(r"[-*+]\s+(?:\[[ xX]\]\s+)?\**([A-Z][A-Z0-9_]*-\d+)\**\s*(\(manual\))?\s*[:.-]\s*(.+)")
_SEPARATOR = re.compile(r"\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?")
_FROM_SECTION = ("requirement_id", "requirement_text", "priority")


def parse(data: bytes, staged: Staged, lookup: ColumnLookup) -> None:
    try:
        lines = data.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError as exc:
        raise Invalid("MALFORMED_ENCODING", f"The file is not UTF-8 at byte {exc.start}.", "Save the file as UTF-8.") from None
    sections: list[dict] = []
    current: dict | None = None
    in_list = False
    fence: str | None = None
    skip_until = 0
    for number, line in enumerate(lines, 1):
        text = line.strip()
        if number <= skip_until:
            continue
        marker = re.match(r"(`{3,}|~{3,})", text)
        if fence or marker:
            # Code samples are never read as rules.
            if fence and text.startswith(fence) and not text.strip(fence[0]):
                fence = None
            elif not fence:
                fence = marker[1]
            _prose(staged, number, text)
            continue
        if not text:
            continue
        heading = _HEADING.fullmatch(text)
        if heading:
            found = _REQUIREMENT.fullmatch(heading[2])
            in_list = False
            if found:
                current = {"id": found[1], "title": found[2], "line": number, "level": len(heading[1]), "text": [], "priority": None,
                           "items": [], "tables": [], "end": number}
                sections.append(current)
            elif current and len(heading[1]) > current["level"]:
                in_list = bool(_LIST_NAME.fullmatch(heading[2]))
                if not in_list:
                    _prose(staged, number, text)
            else:
                current = None
                _prose(staged, number, text)
            continue
        if current is None:
            _prose(staged, number, text)
            continue
        if _LIST_NAME.fullmatch(text):
            in_list = True
            continue
        if priority := _PRIORITY.fullmatch(text):
            if current["priority"] is not None:
                staged.reject({"line": number}, "CONFLICTING_METADATA", f"{current['id']} states its priority twice.")
            elif priority[1].lower() not in model.PRIORITIES:
                staged.reject({"line": number}, "INVALID_PRIORITY", f"Priority {priority[1]!r} is not one of {', '.join(model.PRIORITIES)}.")
            else:
                current["priority"] = priority[1].lower()
            current["end"] = number
            continue
        if "|" in text and number < len(lines) and "-" in lines[number] and _SEPARATOR.fullmatch(lines[number].strip()):
            body = []
            row = number + 2
            while row <= len(lines) and "|" in lines[row - 1]:
                body.append((row, _split(lines[row - 1])))
                row += 1
            current["tables"].append((number, _split(line), body))
            current["end"] = skip_until = row - 1
            continue
        item = _ITEM.fullmatch(text)
        if in_list and item:
            current["items"].append({"id": item[1], "manual": bool(item[2]), "text": item[3], "line": number})
            current["end"] = number
        elif in_list or current["tables"]:
            _prose(staged, number, text)
        else:
            current["text"].append(text)
            current["end"] = number
    if fence:
        staged.warn({"line": len(lines)}, "UNCLOSED_FENCE", "A code block is not closed, so the text after it was not read as requirements.")
    _build(sections, staged, lookup)


def _prose(staged: Staged, number: int, text: str) -> None:
    previous = staged.unresolved[-1] if staged.unresolved else None
    if previous and previous["where"]["end_line"] == number - 1:
        previous["where"]["end_line"] = number
        previous["text"] += "\n" + text
    else:
        staged.unresolved.append({"where": {"line": number, "end_line": number}, "text": text})


def _split(line: str) -> list[str]:
    text = line.strip()
    text = text[1:] if text.startswith("|") else text
    text = text[:-1] if text.endswith("|") and not text.endswith("\\|") else text
    return [c.replace("\\|", "|").strip().strip("`") for c in re.split(r"(?<!\\)\|", text)]


def _build(sections: list[dict], staged: Staged, lookup: ColumnLookup) -> None:
    seen: set[str] = set()
    for section in sections:
        where = {"line": section["line"], "end_line": section["end"]}
        rid = section["id"]
        rows = sum(len(b) for _, _, b in section["tables"])
        if rid in seen:
            staged.count_row()
            staged.reject(where, "DUPLICATE_ID", f"The document repeats the requirement ID {rid}.")
            continue
        seen.add(rid)
        text = " ".join(section["text"])
        if not text:
            staged.count_row()
            staged.reject(where, "MISSING_FIELD", f"{rid} has no requirement text under its heading.")
            continue
        builder = TableBuilder(staged)
        # A missing priority stays missing. The placeholder only lets the table parse and never leaves this function.
        defaults = {"requirement_id": rid, "requirement_text": text, "priority": section["priority"] or "low"}
        for number, header, body in section["tables"]:
            try:
                columns, signature = lookup.resolve(header, _FROM_SECTION)
            except Invalid as exc:
                for row, _ in body or [(number, [])]:
                    staged.count_row()
                    staged.reject({"line": row}, exc.code, exc.message)
                continue
            staged.columns.append({"signature": signature, "sheet": None, "header": header,
                                   "map": {f: header[i] for f, i in columns.items()}})
            for row, record in body:
                if len(record) != len(header):
                    staged.count_row()
                    staged.reject({"line": row}, "WRONG_COLUMN_COUNT", f"The row has {len(record)} columns. The header has {len(header)}.")
                    continue
                values = {f: record[i] for f, i in columns.items()}
                stated = values.get("requirement_id")
                if stated and stated != rid:
                    staged.count_row()
                    staged.reject({"line": row}, "CONFLICTING_METADATA", f"The row names {stated} inside the section for {rid}.")
                    continue
                builder.add(values, {"line": row}, defaults)
        built = builder.build()
        criteria = built[0]["criteria"] if built else []
        by_id = {c["id"]: c for c in criteria}
        ids: set[str] = set()
        for item in section["items"]:
            staged.count_row()
            if item["id"] in ids:
                staged.reject({"line": item["line"]}, "DUPLICATE_ID", f"{rid} repeats the criterion {item['id']}.")
                continue
            ids.add(item["id"])
            if item["id"] in by_id:
                if item["manual"]:
                    staged.reject({"line": item["line"]}, "CONFLICTING_METADATA", f"{rid}/{item['id']} is both manual and a decision table.")
                    continue
                by_id[item["id"]]["text"] = by_id[item["id"]]["text"] or item["text"]
            else:
                criteria.append({"id": item["id"], "kind": "manual" if item["manual"] else "unresolved", "text": item["text"]})
            staged.accepted += 1
        if not rows and not section["items"]:
            staged.count_row()
            staged.accepted += 1
        staged.requirements.append({
            "id": rid, "revision": 1, "priority": section["priority"], "title": section["title"], "text": text,
            "criteria": criteria, "source": [where],
        })
