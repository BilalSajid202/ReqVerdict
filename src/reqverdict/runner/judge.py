"""The trusted comparison of observed and approved outcomes. It runs only in the parent process (TS-04)."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

_NUMERIC = ("integer", "decimal", "float")


def judge(expected: dict, observed: dict, tolerance: str | None) -> tuple[str, str | None]:
    kind, seen = expected["type"], observed["type"]
    if kind == "raises":
        if seen != "raises":
            return "fail", "EXCEPTION_NOT_RAISED"
        return ("pass", None) if expected["value"] in observed["names"] else ("fail", "WRONG_EXCEPTION")
    if seen == "raises":
        return "fail", "UNEXPECTED_EXCEPTION"
    if tolerance is not None and kind in ("integer", "decimal") and seen in _NUMERIC:
        try:
            near = abs(Decimal(str(observed["value"])) - Decimal(str(expected["value"]))) <= Decimal(tolerance)
        except InvalidOperation:  # inf and nan
            near = False
        return ("pass", None) if near else ("fail", "VALUE_MISMATCH")
    if kind == "decimal" and seen in ("decimal", "integer"):
        return ("pass", None) if Decimal(str(observed["value"])) == Decimal(expected["value"]) else ("fail", "VALUE_MISMATCH")
    if kind != seen:
        return "fail", "TYPE_MISMATCH"
    return ("pass", None) if observed["value"] == expected["value"] else ("fail", "VALUE_MISMATCH")
