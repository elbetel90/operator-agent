"""Calls with the owner: the free slots, what may be booked, and which booked calls count toward the goal."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from . import memory, policy, research
from .clock import VirtualClock, parse_time
from .db import Database
from .registry import store
from .services import ServiceError, Services

LIVE = "('waiting', 'approved', 'sending', 'held', 'sent')"


def _iso(t: datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


def refresh(database: Database, clock: VirtualClock, services: Services) -> None:
    """Take over the owner's free slots. When the calendar is down the last known ones stay; booking checks again anyway."""
    if services.calendar is None:
        return
    try:
        free = services.calendar.free()
    except ServiceError:
        return
    with database.write() as db:
        known = [r["slot"] for r in db.execute("SELECT slot FROM slots ORDER BY slot")]
        if known != sorted(free):
            db.execute("DELETE FROM slots")
            db.executemany("INSERT INTO slots (slot) VALUES (?)", [(s,) for s in free])


def say(slot: str) -> str:
    t = parse_time(slot)
    return f"{t:%A} {t.day} {t:%B %Y} at {t:%H:%M} UTC"


def free(db: sqlite3.Connection, now: datetime) -> list[str]:
    """Slots nobody has, as far as we know."""
    taken = {json.loads(r["body"]).get("slot") for r in db.execute(f"SELECT body FROM outbox WHERE kind = 'call' AND status IN {LIVE}")}
    return [r["slot"] for r in db.execute("SELECT slot FROM slots ORDER BY slot") if r["slot"] not in taken and parse_time(r["slot"]) > now]


def _plain(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


def unanswered(db: sqlite3.Connection, person: str | None) -> list[str]:
    since = db.execute("SELECT COALESCE(MAX(rowid), 0) FROM messages WHERE person = ? AND direction = 'out'", (person,)).fetchone()[0]
    return [r["text"] for r in db.execute("SELECT text FROM messages WHERE person = ? AND direction = 'in' AND rowid > ? ORDER BY rowid", (person, since))]


def said(db: sqlite3.Connection, person: str | None, words: str) -> bool:
    """True when these are the person's own words, from the messages we have not answered yet."""
    theirs = " ".join(map(_plain, unanswered(db, person)))
    return bool(_plain(words)) and f" {_plain(words)} " in f" {theirs} "


def _names_slot(text: str, t: datetime) -> bool:
    day = rf"\b{t.day}(?:st|nd|rd|th)? (?:of )?(?:{t:%B}|{t:%b})\b|\b(?:{t:%B}|{t:%b}) {t.day}\b|{t:%Y-%m-%d}|\b{t:%A}\b"
    hour = rf"\b0?{t.hour}:{t:%M}\b" + (rf"|\b{t.hour % 12 or 12} ?{t:%p}\b" if t.minute == 0 else "")
    return bool(re.search(day, text, re.I) and re.search(hour, text, re.I))


_WANTS_CALL = re.compile(r"\b(?:book|schedule|set up|arrange|have an?|jump on|hop on|get on|ready for|grab|reserve|find|pick)\b[^.?!]*\b(?:calls?|meeting|demo|slot|overview|session|chat|walk-?through)\b", re.I)
_NO = re.compile(r"\b(?:not|no|never|don't|cannot|can't|won't|if|unless|before)\b|\?", re.I)


_POLITE = re.compile(r"\b(?:can|could|shall|may) (?:we|you|I)\b", re.I)
_A_TIME = re.compile(r"\d(?::\d\d|\s?(?:am|pm)\b)|\b(?:mon|tues|wednes|thurs|fri|satur|sun)day\b|\b(?:today|tomorrow|tonight)\b|\b(?:this|next) (?:morning|afternoon|evening|month)\b|\bnext week\b|\d{4}-\d\d-\d\d", re.I)


_THIS_WEEK = re.compile(r"\bthis week\b", re.I)


def _soon_enough(words: str, slot: str, now: datetime) -> bool:
    """"This week" is no time, and still rules out a slot that comes later."""
    return not _THIS_WEEK.search(words) or parse_time(slot) <= now + timedelta(days=7)


def _asks_for_a_call(words: str) -> bool:
    said_no = _NO.sub(lambda m: "" if m[0] == "?" and _POLITE.search(words) else m[0], words)
    return bool(_WANTS_CALL.search(words)) and not _NO.search(said_no)


def owed(db: sqlite3.Connection, person: str | None, company: str | None, now: datetime) -> str | None:
    """The slot to book now: they asked for a call, named no time, and the owner lets us take the first free one."""
    if not first_words(db, "book_first_free") or db.execute(f"SELECT 1 FROM outbox WHERE kind = 'call' AND company = ? AND status IN {LIVE}", (company,)).fetchone():
        return None
    said_now = [s for t in unanswered(db, person) for s in re.split(r"(?<=[.!?])\s+|\n+", t)]
    open_ = free(db, now)
    return open_[0] if open_ and any(_asks_for_a_call(s) and not _A_TIME.search(s) and _soon_enough(s, open_[0], now) for s in said_now) else None


def first_words(db: sqlite3.Connection, name: str) -> bool:
    """Whether the owner lets us act on a plain request at once. A rule has to name it; without one we ask the person first."""
    return policy.tier(db, [name]) in ("act", "act_and_tell")


def standing(db: sqlite3.Connection, person: str | None) -> str | None:
    """The state of the person's call: "sent" once it is booked, another state while it is not settled, or None."""
    row = db.execute(f"SELECT status FROM outbox WHERE kind = 'call' AND person = ? AND status IN {LIVE} ORDER BY id DESC LIMIT 1", (person,)).fetchone()
    return row["status"] if row else None


def slot_of(db: sqlite3.Connection, person: str | None) -> str | None:
    """The time of their call, while it stands."""
    row = db.execute(f"SELECT body FROM outbox WHERE kind = 'call' AND person = ? AND status IN {LIVE} ORDER BY id DESC LIMIT 1", (person,)).fetchone()
    return json.loads(row["body"])["slot"] if row else None


def untold(db: sqlite3.Connection, person: str | None, text: str) -> str | None:
    """The time of a call that nobody has named to them yet, and that this text leaves out."""
    slot = slot_of(db, person)
    if slot is None or any(_names_slot(t, parse_time(slot)) for t in [text, *(r["text"] for r in db.execute("SELECT text FROM messages WHERE person = ?", (person,)))]):
        return None
    return say(slot)


def problem(db: sqlite3.Connection, args: dict[str, Any], person: str | None, company: str | None, now: datetime) -> str | None:
    """A call is booked only for a free time that both sides have named and the person agreed to."""
    if not person:
        return "this step is not about a person"
    slot = parse_time(args["slot"])
    if db.execute(f"SELECT 1 FROM outbox WHERE kind = 'call' AND company = ? AND status IN {LIVE}", (company,)).fetchone():
        return "a call with this company is booked already"
    if _iso(slot) not in free(db, now):
        return f"{args['slot']} is not one of the free slots"
    if not said(db, person, args["their_words"]):
        return "their_words must be copied from the message you are answering"
    if first_words(db, "book_first_free") and _iso(slot) == free(db, now)[0] and _asks_for_a_call(args["their_words"]):
        return None  # they asked for a call and named no time
    if not any(_names_slot(r["text"], slot) for r in db.execute("SELECT text FROM messages WHERE person = ?", (person,))):
        return "this time was never named in the conversation: offer it first and book it once they agree"
    return None


def booked(db: sqlite3.Connection, row: sqlite3.Row, at: str) -> None:
    """The call stands. It takes nobody back from the owner, and undoes no opt-out, that came while it was on its way."""
    db.execute("UPDATE pipeline SET stage = 'call_booked', next_step = 'call', next_at = ?, updated_at = ? WHERE person = ? AND stage NOT LIKE 'pilot_%' AND stage NOT IN ('handed_to_owner', 'opted_out')", (json.loads(row["body"])["slot"], at, row["person"]))


# What they told us that decides whether the call counts

def answers(db: sqlite3.Connection, *subjects: str | None) -> dict[str, bool]:
    return {(a := json.loads(r["content"]))["about"]: a["yes"] for r in memory.current(db, "prospect", ("answer",), tuple(s for s in subjects if s))}


def answer_problem(db: sqlite3.Connection, args: dict[str, Any], person: str | None) -> str | None:
    row = db.execute("SELECT product FROM pipeline WHERE person = ?", (person,)).fetchone()
    product = store.get(db, "product", row["product"]) if row and row["product"] else None
    known = ["decides", *(f["id"] for f in product["fit_signs"])] if product else ["decides"]
    if args["about"] not in known:
        return f"about must be one of {known}"
    return None if said(db, person, args["their_words"]) else "their_words must be copied from the message you are answering"


def record_answer(db: sqlite3.Connection, args: dict[str, Any], person: str, company: str, source: str, at: str) -> None:
    subject = person if args["about"] == "decides" else company
    old = [r for r in memory.current(db, "prospect", ("answer",), (subject,)) if json.loads(r["content"])["about"] == args["about"]]
    memory.add(db, scope="prospect", subject=subject, kind="answer", content=json.dumps({"about": args["about"], "yes": args["yes"], "words": args["their_words"]}),
               source=source, at=at, confidence="stated", replaces=old[0]["id"] if old else None)


def _conditions(db: sqlite3.Connection, person: str, company: str) -> dict[str, bool]:
    """The parts of a qualified call that our records can settle. The owner's entry says which of them are needed."""
    decided, told = research.decision(db, company) or {}, answers(db, person, company)
    row = db.execute("SELECT body FROM directory WHERE company = ?", (company,)).fetchone()
    card = json.loads(row["body"]) if row else {}
    name = next((p.get("name") for p in card.get("people", []) if p.get("id") == person), None)
    listed = bool(name and re.search(rf"\b{re.escape(name)}\b", str(card.get("decides", ""))))
    signs = {s: told.get(s, True) for s in decided.get("signs_met", [])} | {s: v for s, v in told.items() if s != "decides"}
    return {"fits": bool(decided.get("fit")) and any(v for s, v in signs.items() if s != "budget") and all(v for s, v in signs.items() if s != "budget"),
            "budget": signs.get("budget", False), "decider": told.get("decides", listed), "booked": True}


def never_asked(db: sqlite3.Connection, person: str | None, company: str | None) -> bool:
    """There is something we do not know about them, no message of ours has asked them anything, and a rule of the owner wants us to."""
    if not person or db.execute("SELECT 1 FROM outbox WHERE person = ? AND status IN ('sent', 'sending', 'approved', 'waiting') AND text LIKE '%?%'", (person,)).fetchone():
        return False
    return first_words(db, "ask_in_first_answer") and not all(_conditions(db, person, company or person.split("/")[0]).values())


def counted(db: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every booked call, with the owner's conditions that are not shown to hold yet."""
    owners = store.entries(db, "owner")
    needed = [c["id"] for c in owners[0]["goal"]["counts_when"]] if owners else []
    out = []
    for r in db.execute("SELECT * FROM outbox WHERE kind = 'call' AND status = 'sent' ORDER BY id").fetchall():
        have = _conditions(db, r["person"], r["company"])
        out.append({"person": r["person"], "slot": json.loads(r["body"]).get("slot"), "sent_at": r["sent_at"], "missing": [c for c in needed if not have.get(c, False)]})
    return out
