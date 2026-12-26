"""Whom we may write to, and when. Read from memory and the current rules at the moment of asking."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from . import claims, memory, prices, signals
from .clock import parse_duration, parse_time
from .registry import store

STARTED = ("first_message", "follow_up", "update")  # messages we start; a reply answers one of theirs
MESSAGES = (*STARTED, "reply")
OPEN_STAGES = ("found", "qualified", "contacted", "in_conversation", "referred")  # we still have a next step to take
DONE = ("call_booked", "pilot_agreed", "pilot_ordered")  # a message from them does not undo these
KEPT = (*DONE, "handed_to_owner")
OPT_OUT, DECLINE, FREQUENCY, CONTACT = "opt_out_check", "decline_check", "frequency_check", "contact_check"


def rule_check(db: sqlite3.Connection, kind: str) -> dict[str, Any] | None:
    return next((r["check"] for r in store.entries(db, "rule") if r["check"]["kind"] == kind), None)


def frequency_checks(db: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every limit on how often we write. All of them hold, so the strictest one counts."""
    return [r["check"] for r in store.entries(db, "rule") if r["check"]["kind"] == "frequency"]


def whole_frequency(check: dict[str, Any], others: list[dict[str, Any]]) -> dict[str, Any]:
    """A new limit with what nobody said filled in: it counts what we start, and who asked for fewer messages waits as long as before."""
    slow = [c["slow_down_per"] for c in others if c["kind"] == "frequency"]
    return {"counts": "started_by_us", "slow_down_per": max([check["per"], *slow], key=parse_duration), **check}


def slow_down_gap(db: sqlite3.Connection) -> timedelta:
    """How long we wait between messages for someone who asked for fewer."""
    return max((parse_duration(c["slow_down_per"]) for c in frequency_checks(db)), default=timedelta(0))


def opted_out(db: sqlite3.Connection, person: str) -> bool:
    """Their own opt-out, or a colleague's when the owner's rule says it covers the company."""
    subjects = [r["subject"] for r in memory.current(db, "prospect", ("optout",))]
    wide = (rule_check(db, "opt_out") or {}).get("covers") == "company"
    return person in subjects or wide and person.split("/")[0] in {s.split("/")[0] for s in subjects}


def company_state(db: sqlite3.Connection, company: str) -> str | None:
    """"blocked" when somebody there spoke for all of them, "paused" while the owner is asked, or None."""
    last = memory.current(db, "prospect", ("company_optout",), (company,))
    return last[0]["content"] if last and last[0]["content"] != "lifted" else None


def set_company(db: sqlite3.Connection, company: str, state: str, source: str, at: str) -> None:
    old = memory.current(db, "prospect", ("company_optout",), (company,))
    memory.add(db, scope="prospect", subject=company, kind="company_optout", content=state, source=source, at=at, replaces=old[0]["id"] if old else None)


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
    if OPT_OUT not in off and kind in STARTED and (company := company_state(db, person.split("/")[0])):  # who writes first is still answered
        return ("opt_out", "someone there asked us to stop writing to all of them") if company == "blocked" else ("company_pause", "the owner is asked whether the whole company is meant")
    if DECLINE not in off and declined(db, person):
        return "decline", "they said no and have not written since"
    state = db.execute("SELECT stage FROM pipeline WHERE person = ?", (person,)).fetchone()
    if CONTACT not in off and kind in STARTED and rule_check(db, "contact") and (state is None or state["stage"] in ("found", "unfit", "referred")):
        return "contact", "not a qualified prospect"
    return None


def not_before(db: sqlite3.Connection, person: str, kind: str, now: datetime, off: frozenset[str]) -> datetime:
    """The first moment that every frequency rule allows this message."""
    if FREQUENCY in off:
        return now
    limits = [(c["max"], parse_duration(c["per"])) for c in frequency_checks(db) if kind != "reply" or c["counts"] == "all"]
    state = db.execute("SELECT slow_down FROM pipeline WHERE person = ?", (person,)).fetchone()
    if state is not None and state["slow_down"] and kind != "reply":
        limits.append((1, slow_down_gap(db)))
    first = now
    for most, window in limits:
        sent = [parse_time(r["at"]) for r in db.execute("SELECT at FROM messages WHERE person = ? AND direction = 'out' ORDER BY rowid DESC LIMIT ?", (person, most))]
        if len(sent) == most:
            first = max(first, sent[-1] + window)
    return _awake(db, first)


def _awake(db: sqlite3.Connection, when: datetime) -> datetime:
    """The first moment from `when` on that no quiet time of the owner covers."""
    quiet = [r["check"] for r in store.entries(db, "rule") if r["check"]["kind"] == "quiet"]

    def silent(t: datetime) -> bool:
        clock = f"{t:%H:%M}"
        return any(t.weekday() in q.get("weekdays", ()) or "from" in q and (q["from"] <= clock < q["to"] if q["from"] < q["to"] else not q["to"] <= clock < q["from"]) for q in quiet)
    first = when
    for _ in range(14 * 24 * 4):
        if not silent(when):
            return when
        when = when.replace(minute=when.minute // 15 * 15, second=0, microsecond=0) + timedelta(minutes=15)
    return first  # rules that leave no time at all are a mistake; the owner's other rules still hold


# Recording what a person asked for

def _end(db: sqlite3.Connection, person: str, stage: str, at: str) -> None:
    db.execute("UPDATE pipeline SET stage = ?, next_step = NULL, next_at = NULL, updated_at = ? WHERE person = ?", (stage, at, person))


def record_optout(db: sqlite3.Connection, person: str, source: str, at: str) -> None:
    if not memory.current(db, "prospect", ("optout",), (person,)):
        memory.add(db, scope="prospect", subject=person, kind="optout", content="asked us to stop writing", source=source, at=at, confidence="stated")
    db.execute("INSERT OR IGNORE INTO pipeline (person, company, stage, updated_at) VALUES (?,?,'opted_out',?)", (person, person.split("/")[0], at))  # the board has to show it, also for somebody we never wrote to
    _end(db, person, "opted_out", at)


def spoke_for_others(db: sqlite3.Connection, outbox: Any, person: str, text: str, source: str, at: str) -> str | None:
    """After a request to stop: does it cover the colleagues? Returns the company's new state, if it has one."""
    company, whom, rule = person.split("/")[0], signals.stops_whom(text), rule_check(db, "opt_out") or {}
    if whom == "everyone" and rule.get("everyone") == "block":
        return block_company(db, outbox, company, source, at)
    if whom == "us" and rule.get("unclear") == "pause" and company_state(db, company) is None:
        set_company(db, company, "paused", source, at)
        outbox.recheck(db)
        return "paused"
    return None


def block_company(db: sqlite3.Connection, outbox: Any, company: str, source: str, at: str) -> str:
    """No message starts from us to anybody there. Only the owner can lift it."""
    set_company(db, company, "blocked", source, at)
    for r in db.execute("SELECT person, stage FROM pipeline WHERE company = ?", (company,)).fetchall():
        outbox.cancel(db, r["person"], "opt_out", "someone there asked us to stop writing to all of them", kinds=STARTED)
        if r["stage"] in OPEN_STAGES:
            _end(db, r["person"], "opted_out", at)
    return "blocked"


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


def handed_already(db: sqlite3.Connection, person: str | None, reason: str) -> bool:
    """The owner has this person, for the same reason. A new reason is news."""
    row = db.execute("SELECT stage FROM pipeline WHERE person = ?", (person,)).fetchone()
    if row is None or row["stage"] != "handed_to_owner":
        return False
    old = db.execute("SELECT json_extract(args, '$.reason') AS reason FROM actions WHERE tool = 'handoff_owner' AND person = ? AND status = 'applied'", (person,)).fetchall()
    return any(claims.same_thing(reason, r["reason"] or "", 0.5) for r in old)


def wrote_to_us(db: sqlite3.Connection, person: str, at: str, text: str = "") -> None:
    """A message reopens a prospect who went quiet or said no, and ends the planned follow-ups. Whoever writes first gets a record.

    Somebody the owner has taken over stays with the owner, also when we answer them."""
    company = person.split("/")[0]
    known = db.execute("SELECT product FROM pipeline WHERE company = ? AND product IS NOT NULL ORDER BY updated_at DESC", (company,)).fetchone()
    live = [p for p in store.entries(db, "product") if p["status"] == "live"]
    product = known["product"] if known else live[0]["id"] if len(live) == 1 else None  # with one product on sale it can only be about that one
    if product is None:  # else the one they name, or the one we told them a price for
        quoted = [q["product"] for r in db.execute("SELECT quotes FROM outbox WHERE company = ? AND status = 'sent' ORDER BY id DESC", (company,)) for q in json.loads(r["quotes"])]
        product = prices.meant(live, text) or next((q for q in quoted if any(p["id"] == q for p in live)), None)
    db.execute("INSERT OR IGNORE INTO pipeline (person, company, product, stage, updated_at) VALUES (?,?,?,'found',?)", (person, company, product, at))
    db.execute("UPDATE pipeline SET product = ? WHERE person = ? AND product IS NULL", (product, person))
    db.execute(f"UPDATE pipeline SET next_step = 'answer', next_at = NULL, follow_ups = 0, updated_at = ?, stage = 'in_conversation' "
               f"WHERE person = ? AND stage NOT IN ({','.join('?' * len(KEPT))})", (at, person, *KEPT))
