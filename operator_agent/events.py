"""The event log and the router. An event is recorded once and goes to exactly one handler."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

from .redact import scrub
from .registry.store import entries

FALLBACK = "*"


SOMEBODY_WAITS = ("reply", "owner_answer", "pilot_agreed", "order_status", "commitment_due")  # a person who wrote to us or ordered


def is_urgent(kind: str, redraft_of: str | None = None) -> bool:
    """Whoever wrote to us comes before the messages we start, our posts and our plans."""
    return kind in SOMEBODY_WAITS or kind == "redraft" and redraft_of in ("reply", "update")


def event_key(event: dict[str, Any]) -> str:
    """The service's own id when there is one. Otherwise sender, time and content, so two real
    messages with the same words stay two events."""
    if event.get("key"):
        return str(event["key"])
    return "sha256:" + hashlib.sha256(json.dumps(event, sort_keys=True, default=str).encode()).hexdigest()


def ingest(db: sqlite3.Connection, event: dict[str, Any], at: str, arrived: bool = True) -> int | None:
    """Record an event. None means it was seen before, and nothing changes."""
    event = {**event, "at": event.get("at") or at}
    if isinstance(event.get("text"), str):
        event["text"] = scrub(event["text"])
    key, person = event_key(event), event.get("prospect")
    company = str(person).split("/")[0] if person else event.get("company")
    done = db.execute("INSERT OR IGNORE INTO events (key, type, company, person, body, at, arrived) VALUES (?,?,?,?,?,?,?)",
                      (key, event["type"], company, person if person and "/" in person else None,
                       json.dumps(event, default=str), event["at"], int(arrived)))
    if not done.rowcount:
        return None
    if event["type"] == "reply":
        db.execute("INSERT INTO messages (id, person, direction, text, at) VALUES (?,?,'in',?,?)",
                   (f"in-{done.lastrowid}", person, event.get("text", ""), event["at"]))
    return done.lastrowid


def route(db: sqlite3.Connection, event_type: str) -> str | None:
    """The one agent whose record names this event type, or the one that takes unmatched events."""
    triggers = {t: a["id"] for a in entries(db, "agent") if not a.get("abstract") for t in a["triggers"]}
    return triggers.get(event_type, triggers.get(FALLBACK))
