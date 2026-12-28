"""Shared decision-table parsing for CSV, XLSX and Markdown tables."""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
from decimal import Decimal
from typing import Any, Callable

from ..core.canonical import MAX_SAFE_INT, digest
from ..core.errors import Invalid
from ..rules import model
from .staging import Staged

REQUIRED = ("requirement_id", "requirement_text", "priority", "criterion_id", "rule_id", "domain", "input_name",
            "lower", "upper", "unit", "operation")
OPTIONAL = ("criterion_text", "notes")
FIELDS = REQUIRED + OPTIONAL
DECISION_FIELDS = tuple(f for f in FIELDS if f not in ("requirement_text", "criterion_text", "notes"))

_ID = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,63}")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_INT = re.compile(r"[+-]?\d{1,16}")
_DATE = re.compile(r"\d{1,4}[/.-]\d{1,2}[/.-]\d{1,4}")
_ROUND = r"(floor|ceil|half_up|half_even|truncate)"
_PERCENT = re.compile(rf"([+-]?\d{{1,6}})\s*(?:%|percent)(?:\s+of\s+([A-Za-z_]\w*))?[\s,]+(?:round\s+)?{_ROUND}", re.I)
_PERCENT_BARE = re.compile(r"[+-]?\d+(?:\.\d+)?\s*(?:%|percent)(?:\s+of\s+\w+)?", re.I)
_PERCENT_CALL = re.compile(rf"{_ROUND}\(\s*([A-Za-z_]\w*)\s*[*×]\s*(\d{{1,6}})\s*/\s*100\s*\)", re.I)
_RAISES = re.compile(r"(?:raises?|error)\s+([A-Za-z_][\w.]*)", re.I)


class Reject(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


class ColumnLookup:
    """Resolve a header row to fields: explicit columns first, then a saved mapping, then exact field names."""

    def __init__(self, explicit: dict[str, str], saved: Callable[[str, str | None], dict | None]):
        unknown = set(explicit) - set(FIELDS)
        if unknown:
            raise Invalid("UNKNOWN_FIELD", f"Unknown column field: {', '.join(sorted(unknown))}.", "Use: " + ", ".join(FIELDS))
        self.explicit, self.saved = explicit, saved

    def resolve(self, header: list[str], given: tuple[str, ...] = (), sheet: str | None = None) -> tuple[dict[str, int], str]:
        signature = digest([_clean(h) for h in header])
        names = [h for h in header if h]
        if len({_clean(h) for h in names}) != len(names):
            raise Invalid("DUPLICATE_HEADER", "The header row repeats a column name.", "Give each column its own name.")
        positions = {_clean(h): i for i, h in enumerate(header) if h}
        exact = {f: f for f in FIELDS if f in {_field(h) for h in names}}
        by_field = {_field(h): i for i, h in enumerate(header) if h}
        chosen: dict[str, int] = {f: by_field[f] for f in exact}
        remembered = self.saved(signature, sheet) if not self.explicit else None
        for field, title in (self.explicit or remembered or {}).items():
            if _clean(title) not in positions:
                raise Invalid("HEADER_UNMAPPED", f"The header has no column named {title!r}.", "Columns found: " + ", ".join(names))
            chosen[field] = positions[_clean(title)]
        missing = [f for f in REQUIRED if f not in chosen and f not in given]
        if missing:
            raise Invalid("HEADER_UNMAPPED", f"These fields have no column: {', '.join(missing)}. Columns found: {', '.join(names)}.",
                          "Map each one with --map field=\"Column title\".", details={"missing": missing, "columns": names})
        if len(set(chosen.values())) != len(chosen):
            raise Invalid("HEADER_UNMAPPED", "Two fields use the same column.", "Map each field to its own column.")
        return chosen, signature


def _clean(title: str) -> str:
    return " ".join(title.split()).casefold()


def _field(title: str) -> str:
    return re.sub(r"[\s-]+", "_", title.strip().casefold())


class TableBuilder:
    """Collect rows into requirements. Rows that share a rule ID add further input conditions to that rule."""

    def __init__(self, staged: Staged):
        self.staged = staged
        self.requirements: dict[str, dict] = {}

    def add(self, values: dict[str, Any], where: dict, defaults: dict[str, str] | None = None) -> None:
        self.staged.count_row()
        try:
            self._add((defaults or {}) | {k: v for k, v in values.items() if v not in (None, "")}, where)
            self.staged.accepted += 1
        except Reject as exc:
            self.staged.reject(where, exc.code, exc.message)
        except Invalid as exc:
            self.staged.reject(where, exc.code, exc.message)

    def _add(self, values: dict[str, Any], where: dict) -> None:
        for field, value in values.items():
            if field in DECISION_FIELDS:
                if isinstance(value, str) and value.lstrip()[:1] == "=":
                    raise Reject("FORMULA_REJECTED", f"{field} contains a formula. Replace it with its approved value.")
                if isinstance(value, (dt.date, dt.time, dt.timedelta)) or (isinstance(value, str) and _DATE.fullmatch(value.strip())):
                    raise Reject("AMBIGUOUS_DATE", f"{field} contains a date. Enter an integer or an unambiguous value.")
        rid = _identifier(values, "requirement_id")
        text = _text(values, "requirement_text")
        priority = _text(values, "priority").lower()
        if priority not in model.PRIORITIES:
            raise Reject("INVALID_PRIORITY", f"Priority {priority!r} is not one of {', '.join(model.PRIORITIES)}.")
        cid = _identifier(values, "criterion_id")
        note = str(values.get("criterion_text", "")).strip()
        operation = values.get("operation")
        manual = isinstance(operation, str) and operation.strip().lower() == "manual"
        parsed = None if manual else self._rule(values, operation)

        requirement = self.requirements.get(rid)
        if requirement and (requirement["text"], requirement["priority"]) != (text, priority):
            raise Reject("CONFLICTING_METADATA", f"{rid} already has a different text or priority in this import.")
        criterion = requirement["criteria"].get(cid) if requirement else None
        kind = "manual" if manual else "table"
        if criterion and criterion["kind"] != kind:
            raise Reject("CONFLICTING_METADATA", f"{rid}/{cid} is both manual and a decision table.")
        if manual:
            if criterion:
                raise Reject("DUPLICATE_ID", f"{rid} repeats the criterion {cid}.")
            if not note:
                raise Reject("MISSING_FIELD", "A manual criterion needs criterion_text.")
        elif criterion:
            self._check_criterion(criterion, parsed, note, f"{rid}/{cid}")
        requirement = self.requirements.setdefault(rid, {
            "id": rid, "text": text, "priority": priority, "criteria": {}, "source": []})
        requirement["source"].append(where)
        if manual:
            requirement["criteria"][cid] = {"id": cid, "kind": "manual", "text": note}
            return
        criterion = requirement["criteria"].setdefault(cid, {
            "id": cid, "kind": "table", "text": note, "unit": parsed["unit"], "inputs": {}, "rows": {}, "outputs": []})
        criterion["inputs"][parsed["input"]["name"]] = parsed["input"]
        row = criterion["rows"].setdefault(parsed["rule"], {"id": parsed["rule"], "when": {}, "expected": parsed["expected"], "source": []})
        row["when"][parsed["input"]["name"]] = parsed["condition"]
        row["source"].append(where)
        if "enum" in parsed["expected"] and parsed["expected"]["enum"] not in criterion["outputs"]:
            criterion["outputs"].append(parsed["expected"]["enum"])

    @staticmethod
    def _check_criterion(criterion: dict, parsed: dict, note: str, key: str) -> None:
        if criterion["unit"] != parsed["unit"]:
            raise Reject("CONFLICTING_METADATA", f"{key} uses the units {criterion['unit']} and {parsed['unit']}.")
        if note and criterion["text"] and note != criterion["text"]:
            raise Reject("CONFLICTING_METADATA", f"{key} has two different criterion texts.")
        name = parsed["input"]["name"]
        if name in criterion["inputs"] and criterion["inputs"][name] != parsed["input"]:
            raise Reject("CONFLICTING_METADATA", f"{key} declares two domains for {name}.")
        row = criterion["rows"].get(parsed["rule"])
        if row:
            if name in row["when"]:
                raise Reject("DUPLICATE_ID", f"{key} repeats the rule {parsed['rule']} for {name}.")
            if row["expected"] != parsed["expected"]:
                raise Reject("CONFLICTING_METADATA", f"{key}/{parsed['rule']} has two different operations.")

    @staticmethod
    def _rule(values: dict[str, Any], operation: Any) -> dict:
        rule = _identifier(values, "rule_id")
        name = _text(values, "input_name")
        if not _NAME.fullmatch(name):
            raise Reject("INVALID_NAME", f"Input name {name!r} is not a valid identifier.")
        unit = _text(values, "unit")
        spec = parse_domain(name, _text(values, "domain"))
        lower, upper = values.get("lower"), values.get("upper")
        if spec["type"] == "integer":
            condition = {"min": _integer(lower, "lower"), "max": _integer(upper, "upper")}
            if condition["min"] > condition["max"]:
                raise Reject("INVALID_BOUNDS", f"The lower bound {condition['min']} is above the upper bound {condition['max']}.")
        else:
            if lower is None:
                raise Reject("MISSING_FIELD", "lower is empty. List the matching values, separated by |.")
            if upper is not None and _choices(upper, spec) != _choices(lower, spec):
                raise Reject("INVALID_BOUNDS", "Categories have no order. Give the same values in lower and upper, or leave upper empty.")
            condition = {"in": _choices(lower, spec)}
        return {"rule": rule, "unit": unit, "input": spec, "condition": condition, "expected": parse_operation(operation, name)}

    def build(self) -> list[dict]:
        out = []
        for raw in self.requirements.values():
            criteria = []
            for criterion in raw["criteria"].values():
                if criterion["kind"] == "manual":
                    criteria.append(criterion)
                    continue
                item = {k: criterion[k] for k in ("id", "kind", "text", "unit")}
                item["inputs"] = list(criterion["inputs"].values())
                item["rows"] = list(criterion["rows"].values())
                if criterion["outputs"]:
                    item["output"] = {"type": "enum", "values": criterion["outputs"]}
                criteria.append(item)
            requirement = {"id": raw["id"], "revision": 1, "priority": raw["priority"], "title": raw.get("title", ""),
                           "text": raw["text"], "criteria": criteria}
            try:
                out.append(model.normalize_requirement(requirement, raw["source"]))
            except Invalid as exc:
                # The rows were individually valid but do not combine into a rule table.
                self.staged.accepted -= len(raw["source"])
                for where in raw["source"]:
                    self.staged.reject(where, exc.code, exc.message)
        return out


def _text(values: dict, field: str) -> str:
    value = values.get(field)
    if value is None or not str(value).strip():
        raise Reject("MISSING_FIELD" if field != "unit" else "MISSING_UNIT", f"{field} is empty.")
    text = str(value).strip()
    if any(ord(c) < 32 and c not in "\n\t\r" for c in text):
        raise Reject("INVALID_TEXT", f"{field} contains control characters.")
    if len(text) > 20_000:
        raise Reject("INVALID_TEXT", f"{field} is too long.")
    return text


def _identifier(values: dict, field: str) -> str:
    text = _text(values, field)
    if not _ID.fullmatch(text):
        raise Reject("INVALID_ID", f"{field} {text[:40]!r} is not a valid ID. Start with a letter, then use letters, digits, '_', '.' or '-'.")
    return text


def _integer(value: Any, field: str) -> int:
    if value is None:
        raise Reject("MISSING_FIELD", f"{field} is empty.")
    if isinstance(value, bool):
        raise Reject("INVALID_NUMBER", f"{field} is true/false, not an integer.")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, str) and _INT.fullmatch(value.strip()):
        value = int(value)
    if not isinstance(value, int):
        raise Reject("INVALID_NUMBER", f"{field} {str(value)[:40]!r} is not a whole number. Do not use separators or decimals.")
    if abs(value) > MAX_SAFE_INT:
        raise Reject("INVALID_NUMBER", f"{field} is too large to store exactly.")
    return value


def _choices(value: Any, spec: dict) -> list:
    parts = [str(value).lower()] if isinstance(value, bool) else [p.strip() for p in str(value).split("|")]
    if spec["type"] == "boolean":
        if any(p.lower() not in ("true", "false") for p in parts):
            raise Reject("INVALID_VALUE", "A boolean input accepts only true or false.")
        return [v for v in (False, True) if str(v).lower() in [p.lower() for p in parts]]
    unknown = [p for p in parts if p not in spec["values"]]
    if unknown:
        raise Reject("INVALID_VALUE", f"{unknown[0]!r} is not in the declared domain.")
    return [v for v in spec["values"] if v in parts]


def parse_domain(name: str, text: str) -> dict:
    match = re.fullmatch(r"([+-]?\d{1,16})\s*(?:\.\.|to|through)\s*([+-]?\d{1,16})", text, re.I)
    if match:
        low, high = _integer(match.group(1), "domain"), _integer(match.group(2), "domain")
        if low > high:
            raise Reject("INVALID_DOMAIN", "The domain minimum is above its maximum.")
        return {"name": name, "type": "integer", "min": low, "max": high}
    if text.lower() in ("boolean", "true|false", "false|true"):
        return {"name": name, "type": "boolean"}
    parts = [p.strip() for p in text.split("|")]
    if len(parts) > 1 and all(parts):
        if len(set(parts)) != len(parts):
            raise Reject("INVALID_DOMAIN", "The domain repeats a value.")
        return {"name": name, "type": "enum", "values": parts}
    raise Reject("INVALID_DOMAIN", f"Domain {text[:60]!r} is not understood. Use 0..1000, GOLD|SILVER or boolean.")


def parse_operation(value: Any, input_name: str) -> dict:
    """A closed grammar. Nothing here evaluates source text."""
    if value is None or (isinstance(value, str) and not value.strip()):
        raise Reject("MISSING_OUTCOME", "operation is empty.")
    if isinstance(value, bool):
        return {"constant": value}
    if isinstance(value, (int, float, Decimal)):
        if isinstance(value, float) and not value.is_integer():
            raise Reject("AMBIGUOUS_NUMBER", f"operation is the number {value}. Write '10% floor' for a percentage or 'decimal 1.5'.")
        return {"constant": _integer(value, "operation")}
    text = str(value).strip()
    if _INT.fullmatch(text):
        return {"constant": _integer(text, "operation")}
    if text.lower() in ("true", "false"):
        return {"constant": text.lower() == "true"}
    if match := _PERCENT.fullmatch(text):
        return {"percent": int(match[1]), "round": match[3].lower(), **({"of": match[2]} if match[2] else {})}
    if match := _PERCENT_CALL.fullmatch(text):
        return {"percent": int(match[3]), "round": match[1].lower(), "of": match[2]}
    if _PERCENT_BARE.fullmatch(text):
        raise Reject("MISSING_ROUNDING", "A percentage needs a rounding rule, for example '10% floor'.")
    if match := _RAISES.fullmatch(text):
        return {"raises": match[1]}
    keyword, _, rest = text.partition(" ")
    rest = rest.strip()
    if rest and keyword.lower() == "enum":
        return {"enum": rest}
    if rest and keyword.lower() == "text":
        return {"constant": rest}
    if keyword.lower() == "decimal" and re.fullmatch(r"-?\d{1,18}(\.\d{1,12})?", rest):
        return {"decimal": rest}
    raise Reject("UNSUPPORTED_OPERATION", f"Operation {text[:60]!r} is not supported. Use a whole number, true, false, 'text X', "
                 "'enum X', 'decimal 1.5', 'raises ValueError' or '10% floor'.")


def parse_csv(data: bytes, staged: Staged, lookup: ColumnLookup) -> None:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise Invalid("MALFORMED_ENCODING", f"The file is not UTF-8 at byte {exc.start}.", "Export the CSV as UTF-8.") from None
    if "\0" in text:
        raise Invalid("MALFORMED_ENCODING", "The file contains NUL characters.", "Export the CSV as UTF-8.")
    csv.field_size_limit(1_000_000)
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    builder = TableBuilder(staged)
    columns: dict[str, int] | None = None
    width = previous = 0
    try:
        for record in reader:
            where = {"line": previous + 1, "end_line": reader.line_num}
            previous = reader.line_num
            if not any(c.strip() for c in record):
                staged.ignore(where, "empty row")
                continue
            if columns is None:
                header = [c.strip() for c in record]
                columns, signature = lookup.resolve(header)
                width = len(header)
                staged.columns.append({"signature": signature, "sheet": None, "header": header,
                                       "map": {f: header[i] for f, i in columns.items()}})
                continue
            if len(record) != width:
                staged.count_row()
                staged.reject(where, "WRONG_COLUMN_COUNT", f"The row has {len(record)} columns. The header has {width}.")
                continue
            builder.add({f: record[i] for f, i in columns.items()}, where)
    except csv.Error as exc:
        raise Invalid("MALFORMED_CSV", f"The CSV is malformed near line {reader.line_num}: {exc}.", "Correct the quoting.") from None
    staged.requirements = builder.build()
