"""AI settings of one user, outside every project. No file means that AI is off. Projects cannot change them (AI-05)."""

from __future__ import annotations

import copy
import re

from ..core import schema
from ..core.admin import offline_locked
from ..core.canonical import loads_strict, pretty
from ..core.errors import Invalid
from ..core.files import FileLock, atomic_write
from ..project.store import home

LIMITS = {"input_tokens": 4000, "output_tokens": 1000, "timeout_seconds": 30, "daily_requests": 20}


def _path():
    return home() / "ai.json"


def load() -> dict:
    try:
        return schema.check(loads_strict(_path().read_bytes(), "AI settings"), "ai.v1", "AI settings")
    except FileNotFoundError:
        return {"schema_version": 1, "profiles": {}, "limits": dict(LIMITS)}


def profile(name: str) -> dict:
    found = load()["profiles"].get(name)
    if found is None:
        raise Invalid("AI_OFF", f"There is no AI profile {name}. AI is off until you create one.", "Run 'reqverdict ai configure' in a terminal, if you want it.")
    return found | {"name": name}


def configure(name: str, values: dict, limits: dict) -> dict:
    """The caller has already asked the user. There is no default provider or model."""
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}", name):
        raise Invalid("INVALID_PROFILE", "The AI profile name may use letters, digits, '-' and '_'.")
    if (values.get("provider") == "local") != ("endpoint" in values):
        raise Invalid("INVALID_PROFILE", "Only a local profile has an endpoint, and it needs one.", "Use http://127.0.0.1:<port>/v1/chat/completions.")
    with FileLock(home() / "ai.lock"):
        now = load()
        now["profiles"][name] = values
        now["limits"] |= limits
        schema.check(now, "ai.v1", "AI settings")
        if "daily_cost" in now["limits"] and any(p["provider"] != "local" and "pricing" not in p for p in now["profiles"].values()):
            raise Invalid("PRICING_REQUIRED", "A daily cost limit needs prices for every hosted profile.", "Add --input-price and --output-price.")
        atomic_write(_path(), pretty(now))
    return copy.deepcopy(now)


def remove(name: str) -> None:
    with FileLock(home() / "ai.lock"):
        now = load()
        if now["profiles"].pop(name, None) is None:
            raise Invalid("UNKNOWN_PROFILE", f"There is no AI profile {name}.")
        atomic_write(_path(), pretty(now))


def network_mode() -> str:
    """The text that status views show. Off is the default."""
    if offline_locked():
        return "off, locked by the administrator"
    hosted = sorted(n for n, p in load()["profiles"].items() if p["provider"] != "local")
    return f"offline until you confirm an AI request ({', '.join(hosted)})" if hosted else "off"
