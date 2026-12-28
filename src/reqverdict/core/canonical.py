"""Canonical JSON, digests and strict JSON loading."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from typing import Any

from .errors import Invalid

# Integers must survive Excel and JavaScript, which both store IEEE doubles.
MAX_SAFE_INT = 2**53 - 1


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def digest(obj: Any) -> str:
    return hashlib.sha256(canonical(obj).encode("utf-8", "surrogatepass")).hexdigest()


def clone(obj: Any) -> Any:
    """A deep copy of plain JSON data. Several times faster than copy.deepcopy."""
    return json.loads(json.dumps(obj, ensure_ascii=False))


def digest_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def pretty(obj: Any) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False) + "\n"


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict:
    out: dict = {}
    for key, value in pairs:
        if key in out:
            raise Invalid("DUPLICATE_KEY", f"JSON object repeats the key {key!r}.", "Remove the repeated key.")
        out[key] = value
    return out


def _no_constant(name: str) -> Any:
    raise Invalid("INVALID_JSON", f"JSON contains the non-finite number {name}.", "Use a finite number.")


def loads_strict(text: str | bytes, what: str = "document") -> Any:
    try:
        if isinstance(text, bytes):
            text = text.decode("utf-8-sig")
        value = json.loads(text, object_pairs_hook=_no_duplicates, parse_constant=_no_constant)
        # A lone surrogate escape parses but cannot be hashed or written back as UTF-8.
        json.dumps(value, ensure_ascii=False).encode("utf-8")
        return value
    except Invalid:
        raise
    except UnicodeError as exc:
        raise Invalid("MALFORMED_ENCODING", f"The {what} is not valid UTF-8 ({exc.reason}).",
                      "Save the file as UTF-8.") from None
    except RecursionError:
        raise Invalid("INVALID_JSON", f"The {what} is nested too deeply.", "Reduce the nesting.") from None
    except ValueError as exc:
        raise Invalid("INVALID_JSON", f"The {what} is not valid JSON: {exc}", "Correct the JSON syntax.") from None


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def iso(moment: dt.datetime | None = None) -> str:
    return (moment or utc_now()).astimezone(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_iso(text: str) -> dt.datetime:
    try:
        value = dt.datetime.fromisoformat(text)
    except (TypeError, ValueError):
        raise Invalid("INVALID_TIME", f"{text!r} is not an ISO 8601 time.", "Use a value such as 2027-01-31T17:00:00Z.") from None
    if value.tzinfo is None:
        raise Invalid("AMBIGUOUS_TIME", f"{text!r} has no time zone.", "Add Z or an offset such as +05:00.")
    return value.astimezone(dt.timezone.utc)
