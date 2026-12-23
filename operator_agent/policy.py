"""Which tier an action gets. Read from the current rule entries each time; the strictest one wins."""

from __future__ import annotations

import re
import sqlite3
from typing import Iterable

from . import memory
from .parts import TIERS
from .registry import store

UNNAMED = "wait"  # an action that no rule names waits for the owner


def tier(db: sqlite3.Connection, names: Iterable[str], floor: str = "act") -> str:
    tiers: dict[str, str] = {}
    for rule in store.entries(db, "rule"):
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
