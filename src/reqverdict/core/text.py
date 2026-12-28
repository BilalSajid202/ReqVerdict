"""Neutralize untrusted text before it reaches a terminal, spreadsheet or page."""

from __future__ import annotations

import unicodedata

_KEEP = {"\n", "\t"}


def plain(value: object, limit: int = 4000) -> str:
    """Drop control, bidirectional and invisible formatting characters that could disguise text."""
    text = str(value)
    text = "".join(c if c in _KEEP or unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co", "Cn") else "\ufffd" for c in text)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def one_line(value: object, limit: int = 300) -> str:
    return " ".join(plain(value, limit * 4).split())[:limit]


def spreadsheet_safe(value: object) -> object:
    """Prefix text that a spreadsheet could run as a formula. Numbers stay numbers."""
    if not isinstance(value, str):
        return value
    text = plain(value, 32_000)
    return "'" + text if text.lstrip()[:1] in ("=", "+", "-", "@") or text[:1] in ("\t", "\n", "\r") else text
