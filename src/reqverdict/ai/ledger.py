"""Local usage ledger. It holds no prompt, response, key, project name or path (AI-08)."""

from __future__ import annotations

import contextlib
import datetime as dt
import math
import sqlite3

from ..core.canonical import iso, utc_now
from ..core.errors import Incomplete, Invalid
from ..project.store import home

RETENTION_DAYS = 30
_SCHEMA = """CREATE TABLE IF NOT EXISTS usage (id INTEGER PRIMARY KEY, utc TEXT NOT NULL, adapter TEXT NOT NULL, model TEXT NOT NULL, action TEXT NOT NULL,
 outcome TEXT NOT NULL, input_tokens INTEGER, output_tokens INTEGER)"""


@contextlib.contextmanager
def _open():
    home().mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(home() / "ai-usage.sqlite3", timeout=10, isolation_level=None)
    try:
        db.execute("BEGIN IMMEDIATE")
        db.execute(_SCHEMA)
        yield db
        db.execute("COMMIT")
    finally:
        db.close()


def cost(pricing: dict, input_tokens: int, output_tokens: int) -> float:
    return (input_tokens * pricing["input_per_million"] + output_tokens * pricing["output_per_million"]) / 1_000_000


def reserve(profile: dict, action: str, limits: dict, input_estimate: int, prices: dict) -> int:
    """Count the request before it is sent, so a crash or a parallel request cannot pass a cap."""
    since = iso(utc_now().replace(hour=0, minute=0, second=0, microsecond=0))
    with _open() as db:
        db.execute("DELETE FROM usage WHERE utc < ?", (iso(utc_now() - dt.timedelta(days=RETENTION_DAYS)),))
        rows = db.execute("SELECT adapter, model, input_tokens, output_tokens FROM usage WHERE utc >= ? AND outcome != 'not_sent'", (since,)).fetchall()
        if len(rows) >= limits["daily_requests"]:
            raise Incomplete("BUDGET_EXHAUSTED", f"The daily limit of {limits['daily_requests']} AI requests is used up.", "Continue without AI, or raise the limit yourself.")
        if "daily_cost" in limits and profile["provider"] != "local":
            if "pricing" not in profile:
                raise Invalid("PRICING_REQUIRED", "A daily cost limit needs prices for this profile.", "Configure the profile again with its prices.")
            spent = cost(profile["pricing"], input_estimate, limits["output_tokens"])
            for adapter, model, used_in, used_out in rows:
                if adapter != "local":  # Unknown usage counts as the maximum. Unknown prices count as the highest one configured.
                    price = prices.get((adapter, model)) or max(prices.values(), key=lambda p: p["input_per_million"] + p["output_per_million"])
                    spent += cost(price, limits["input_tokens"] if used_in is None else used_in, limits["output_tokens"] if used_out is None else used_out)
            if math.isnan(spent) or spent > limits["daily_cost"]:
                raise Incomplete("BUDGET_EXHAUSTED", "This request could pass the daily cost limit.", "Continue without AI, or raise the limit yourself.")
        cursor = db.execute("INSERT INTO usage (utc, adapter, model, action, outcome) VALUES (?, ?, ?, ?, 'sent')", (iso(), profile["provider"], profile["model"], action))
        return cursor.lastrowid


def finish(row: int, outcome: str, usage: dict) -> None:
    with _open() as db:
        db.execute("UPDATE usage SET outcome = ?, input_tokens = ?, output_tokens = ? WHERE id = ?", (outcome, usage.get("input"), usage.get("output"), row))


def entries() -> list[dict]:
    if not (home() / "ai-usage.sqlite3").exists():
        return []
    with _open() as db:
        names = ("utc", "adapter", "model", "action", "outcome", "input_tokens", "output_tokens")
        return [dict(zip(names, r)) for r in db.execute(f"SELECT {', '.join(names)} FROM usage ORDER BY id")]
