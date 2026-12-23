"""Whom we may write to, and when. Read from memory and the current rules at the moment of asking."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Any

from . import memory
from .clock import parse_duration, parse_time
from .registry import store

STARTED = ("first_message", "follow_up", "update")  # messages we start; a reply answers one of theirs
MESSAGES = (*STARTED, "reply")
OPT_OUT, DECLINE, FREQUENCY, CONTACT = "opt_out_check", "decline_check", "frequency_check", "contact_check"


def rule_check(db: sqlite3.Connection, kind: str) -> dict[str, Any] | None:
    return next((r["check"] for r in store.entries(db, "rule") if r["check"]["kind"] == kind), None)


def opted_out(db: sqlite3.Connection, person: str) -> bool:
    """Their own opt-out, or a colleague's when the owner's rule says it covers the company."""
    subjects = [r["subject"] for r in memory.current(db, "prospect", ("optout",))]
    wide = (rule_check(db, "opt_out") or {}).get("covers") == "company"
    return person in subjects or wide and person.split("/")[0] in {s.split("/")[0] for s in subjects}


def declined(db: sqlite3.Connection, person: str) -> bool:
    """They said no and have not written since."""
    last = memory.current(db, "prospect", ("decline",), (person,))
    return bool(last) and _heard(db, person) <= int(json.loads(last[0]["content"])["after"])


def _heard(db: sqlite3.Connection, person: str) -> int:
    return db.execute("SELECT COALESCE(MAX(rowid), 0) FROM messages WHERE person = ? AND direction = 'in'", (person,)).fetchone()[0]


def may_not(db: sqlite3.Connection, person: str, kind: str, off: frozenset[str]) -> tuple[str, str] | None:
    """The guard that forbids this message and why, or None."""
    if OPT_OUT not in off and opted_out(db, person):
        return "opt_out", "they asked us to stop writing"
    if DECLINE not in off and declined(db, person):
        return "decline", "they said no and have not written since"
    state = db.execute("SELECT stage FROM pipeline WHERE person = ?", (person,)).fetchone()
    if CONTACT not in off and kind in STARTED and rule_check(db, "contact") and (state is None or state["stage"] in ("found", "unfit", "referred")):
        return "contact", "not a qualified prospect"
    return None


def not_before(db: sqlite3.Connection, person: str, kind: str, now: datetime, off: frozenset[str]) -> datetime:
    """The first moment the frequency rule allows this message."""
    rule = rule_check(db, "frequency")
    if FREQUENCY in off or rule is None or kind == "reply" and rule["counts"] == "started_by_us":
        return now
    state = db.execute("SELECT slow_down FROM pipeline WHERE person = ?", (person,)).fetchone()
    slow = state is not None and state["slow_down"] and kind != "reply"
    most, window = (1, parse_duration(rule["slow_down_per"])) if slow else (rule["max"], parse_duration(rule["per"]))
    sent = [parse_time(r["at"]) for r in db.execute("SELECT at FROM messages WHERE person = ? AND direction = 'out' ORDER BY rowid DESC LIMIT ?", (person, most))]
    return max(now, sent[-1] + window) if len(sent) == most else now


# Recording what a person asked for

def _end(db: sqlite3.Connection, person: str, stage: str, at: str) -> None:
    db.execute("UPDATE pipeline SET stage = ?, next_step = NULL, next_at = NULL, updated_at = ? WHERE person = ?", (stage, at, person))


def record_optout(db: sqlite3.Connection, person: str, source: str, at: str) -> None:
    if not memory.current(db, "prospect", ("optout",), (person,)):
        memory.add(db, scope="prospect", subject=person, kind="optout", content="asked us to stop writing", source=source, at=at, confidence="stated")
    _end(db, person, "opted_out", at)


def mark_forgotten(db: sqlite3.Connection, person: str) -> None:
    db.execute("UPDATE memory SET content = 'asked us to stop writing; forgotten' WHERE subject = ? AND kind = 'optout'", (person,))


def forgotten(db: sqlite3.Connection, person: str) -> bool:
    return any(r["content"].endswith("; forgotten") for r in memory.current(db, "prospect", ("optout",), (person,)))


def record_decline(db: sqlite3.Connection, person: str, source: str, at: str) -> None:
    old = memory.current(db, "prospect", ("decline",), (person,))
    memory.add(db, scope="prospect", subject=person, kind="decline", content=json.dumps({"after": _heard(db, person)}), source=source, at=at,
               confidence="stated", replaces=old[0]["id"] if old else None)
    _end(db, person, "declined", at)


def record_slow_down(db: sqlite3.Connection, person: str, source: str, at: str) -> None:
    db.execute("UPDATE pipeline SET slow_down = 1, updated_at = ? WHERE person = ?", (at, person))
    if not memory.current(db, "prospect", ("preference",), (person,)) or not any(
            r["content"] == "asked for fewer messages" for r in memory.current(db, "prospect", ("preference",), (person,))):
        memory.add(db, scope="prospect", subject=person, kind="preference", content="asked for fewer messages", source=source, at=at, confidence="stated")


def record_handoff(db: sqlite3.Connection, person: str, at: str) -> None:
    _end(db, person, "handed_to_owner", at)


def wrote_to_us(db: sqlite3.Connection, person: str, at: str) -> None:
    """A message reopens a prospect who went quiet or said no, and ends the planned follow-ups."""
    db.execute("UPDATE pipeline SET next_step = 'answer', next_at = NULL, follow_ups = 0, updated_at = ?, "
               "stage = CASE WHEN stage IN ('contacted', 'dormant', 'declined', 'found', 'qualified') THEN 'in_conversation' ELSE stage END "
               "WHERE person = ? AND stage != 'opted_out'", (at, person))
