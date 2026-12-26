"""Which tier an action gets. Read from the current rule entries each time; the strictest one wins."""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any, Iterable

from . import memory
from .parts import TIERS
from .registry import store

UNNAMED = "wait"  # an action that no rule names waits for the owner


def small(db: sqlite3.Connection, company: str | None) -> list[dict[str, Any]]:
    """The rules that hold for companies below a size, and for this one. They are met once the owner has approved an order of theirs."""
    rules = [r for r in store.entries(db, "rule") if r["check"].get("companies_below")]
    if not rules or not company or db.execute("SELECT 1 FROM approvals a JOIN outbox o ON o.id = a.outbox WHERE o.company = ? AND o.kind = 'pilot_order' AND a.status = 'approved'", (company,)).fetchone():
        return []
    card = db.execute("SELECT body FROM directory WHERE company = ?", (company,)).fetchone()
    size = json.loads(card["body"]).get("size") if card else None
    return [r for r in rules if isinstance(size, (int, float)) and size < r["check"]["companies_below"]]


def tier(db: sqlite3.Connection, names: Iterable[str], floor: str = "act", company: str | None = None) -> str:
    tiers: dict[str, str] = {}
    for rule in [*(r for r in store.entries(db, "rule") if not r["check"].get("companies_below")), *small(db, company)]:
        for name, value in rule["check"].get("tiers", {}).items():
            tiers[name] = max(tiers.get(name, "act"), value, key=TIERS.index)
    return max([floor, *(tiers.get(n, UNNAMED) for n in names)], key=TIERS.index)


def fits_template(db: sqlite3.Connection, name: str | None, text: str) -> bool:
    """The text is an approved template with only its {slots} filled in. An agent saying so is not enough."""
    if not name:
        return False
    for t in memory.current(db, "business", ("template",), (name,), "approved"):
        parts = re.split(r"\{\w+\}", t["content"])
        if re.fullmatch(r"[^\n.!?]{1,60}".join(map(re.escape, parts)), text.strip()):
            return True
    return False
