"""Wording checks. These are review suggestions and never change a rule (RU-04)."""

from __future__ import annotations

import re
from decimal import Decimal

_VAGUE = re.compile(
    r"\b(appropriate(?:ly)?|approximately|about|adequate|as needed|as soon as possible|etc\.?|fast|quick(?:ly)?|flexible|"
    r"large|small|normal(?:ly)?|usual(?:ly)?|prompt(?:ly)?|reasonable|reasonably|significant|sufficient|some|several|"
    r"timely|user[- ]friendly|where possible|if possible|may|might|should|soon|TBD|TBC)\b", re.I)
_OPEN_RANGE = re.compile(r"\b(between|from\s+\S+\s+to|up to|until|within|over|under)\b[^.;]*?\d", re.I)
_CLOSED = re.compile(r"\b(inclusive(?:ly)?|exclusive(?:ly)?|strictly|or more|or less|at least|at most|including|excluding)\b", re.I)
_NUMBER = re.compile(r"(?<![\w.-])(?:(?P<pre>[$€£]|[A-Z]{3})\s?)?(?P<num>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
                     r"(?P<post>\s?(?:%|percent\b|[A-Za-z]+))?")
_THRESHOLD = re.compile(r"\b(above|over|exceeds?|exceeding|more than|greater than|below|under|less than|at least|at most|up to|"
                        r"or more|or less|minimum|maximum|between)\b", re.I)


def check(requirement: dict) -> list[dict]:
    text = requirement["text"]
    out: list[dict] = []

    def suggest(code: str, message: str) -> None:
        out.append({"code": code, "severity": "suggestion", "requirement": requirement["id"], "criterion": None, "rows": [],
                    "sources": [], "witness": None, "message": message})

    vague = sorted({m.group(0).lower() for m in _VAGUE.finditer(text)})
    if vague:
        suggest("AMBIGUOUS_TERM", "Terms open to interpretation: " + ", ".join(vague) + ".")
    if _OPEN_RANGE.search(text) and not _CLOSED.search(text):
        suggest("UNCLEAR_INCLUSIVITY", "The wording gives a range without saying whether its ends are included.")
    bare = [m.group("num") for m in _NUMBER.finditer(text) if not m.group("pre") and not (m.group("post") or "").strip()]
    if bare:
        suggest("UNSPECIFIED_UNIT", "Numbers without a unit: " + ", ".join(dict.fromkeys(bare)) + ".")
    stray = _unmatched_thresholds(requirement)
    if stray:
        suggest("POSSIBLE_THRESHOLD_MISMATCH", "Thresholds in the wording that match no table boundary: " + ", ".join(stray) + ".")
    return out


def _unmatched_thresholds(requirement: dict) -> list[str]:
    boundaries: set[int] = set()
    for criterion in requirement["criteria"]:
        for spec in criterion.get("inputs", []):
            if spec["type"] == "integer":
                boundaries |= {spec["min"], spec["max"]}
        for row in criterion.get("rows", []):
            for condition in row["when"].values():
                if "min" in condition:
                    boundaries |= {condition["min"], condition["max"]}
    if not boundaries:
        return []
    near = {b + d for b in boundaries for d in (-1, 0, 1)}
    out = []
    for sentence in re.split(r"(?<=[.;])\s", requirement["text"]):
        if not _THRESHOLD.search(sentence):
            continue
        for match in _NUMBER.finditer(sentence):
            if (match.group("post") or "").strip().lower() in ("%", "percent"):
                continue
            value = Decimal(match.group("num").replace(",", ""))
            # Tables often use minor units such as cents.
            if value not in near and value * 100 not in near:
                out.append(match.group("num"))
    return list(dict.fromkeys(out))
