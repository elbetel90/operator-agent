"""Carry out the actions that change only our own records. Messages and orders go through the outbox instead."""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from . import memory, people, research
from .clock import parse_time
from .registry import store

FIRST = ("record_optout", "record_decline", "record_slow_down")  # done before anything else in a step
APPLIES = {*FIRST, "handoff_owner", "request_discount", "propose_rule", "contact_referred", "schedule_followup", "close_commitment", "write_plan",
           "qualify", "search_market"}
ABOUT_A_PERSON = {*FIRST, "handoff_owner", "request_discount", "contact_referred", "schedule_followup", "close_commitment"}


def _slug(text: str, most: int = 5) -> str:
    return "-".join(re.findall(r"[a-z0-9]+", text.lower())[:most])


def problem(db: sqlite3.Connection, tool: str, args: dict[str, Any], company: str | None) -> str | None:
    """What our records say against an action, told to the agent while it can still correct it."""
    return research.problem(db, args, company) if tool == "qualify" else None


def apply(db: sqlite3.Connection, outbox: Any, tool: str, args: dict[str, Any], *, agent: str, person: str | None,
          company: str | None, source: str, at: str) -> str | None:
    """Do it now. Returns why it could not be done, if so."""
    if tool in ABOUT_A_PERSON and not person:
        return "this step is not about a person"
    if tool == "record_optout":
        people.record_optout(db, person, source, at)
        outbox.cancel(db, person, "opt_out", "they asked us to stop writing")
    elif tool == "record_decline":
        people.record_decline(db, person, source, at)
        outbox.cancel(db, person, "decline", "they said no")
    elif tool == "record_slow_down":
        people.record_slow_down(db, person, source, at)
        outbox.recheck(db)
    elif tool == "handoff_owner":
        people.record_handoff(db, person, at)
        outbox.cancel(db, person, "handoff", "handed to the owner", kinds=("first_message", "follow_up"))
    elif tool == "request_discount":  # reached only once the owner has approved it
        tell_agent(db, agent, person, company, source, f"The owner approved {args['percent']:g}% off for this person.", at)
    elif tool == "propose_rule":
        rules, owner = store.entries(db, "rule"), store.entries(db, "owner")[0]
        done = store.put(db, "rule", {"id": f"{_slug(args['text'])}-{len(rules) + 1}", "number": max((r["number"] for r in rules), default=0) + 1,
                                      "text": args["text"], "owner": owner["id"], "scope": "business", "check": {"kind": "advice"},
                                      "source": f"said by {args['said_by']}, {source}"}, at=at, source=source)
        return "; ".join(done.errors) or None
    elif tool == "contact_referred":
        new = f"{company}/{_slug(args['name'], 3)}"
        if people.opted_out(db, new) or db.execute("SELECT 1 FROM pipeline WHERE person = ?", (new,)).fetchone():
            return "we already know this person"
        product = db.execute("SELECT product FROM pipeline WHERE person = ?", (person,)).fetchone()
        db.execute("INSERT INTO pipeline (person, company, product, stage, updated_at) VALUES (?,?,?,'qualified',?)",
                   (new, company, product["product"] if product else None, at))
        memory.add(db, scope="prospect", subject=new, kind="fact", content=f"{args['name']}, {args['role']}, named to us by {person}", source=source, at=at)
        db.execute("INSERT INTO events (key, type, company, person, body, at) VALUES (?,'qualified',?,?,?,?)",
                   (f"referred|{new}", company, new, json.dumps({"type": "qualified", "prospect": new, "key": f"referred|{new}", "at": at}), at))
    elif tool == "schedule_followup":
        if parse_time(args["at"]) <= parse_time(at):
            return "the time has passed"
        db.execute("UPDATE pipeline SET next_step = 'follow_up', next_at = ?, updated_at = ? WHERE person = ? AND stage NOT IN ('opted_out', 'declined')",
                   (args["at"], at, person))
    elif tool == "close_commitment":
        done = db.execute("UPDATE memory SET status = ? WHERE id = ? AND kind = 'commitment' AND status = 'active' AND subject = ?",
                          (args["how"], args["id"], person))
        return None if done.rowcount else "no such open promise to this person"
    elif tool == "qualify":
        return research.qualify(db, args, company, source, at)
    elif tool == "search_market":
        return research.search(db, args["query"], at)
    elif tool == "write_plan":
        old = memory.current(db, "work", ("plan",), ("plan",))
        memory.add(db, scope="work", subject="plan", kind="plan", content=json.dumps(args), source=source, at=at, replaces=old[0]["id"] if old else None)
    return None


def tell_agent(db: sqlite3.Connection, agent: str, person: str | None, company: str | None, about: str, said: str, at: str) -> None:
    """Wake the agent that asked, with the owner's answer."""
    key = f"owner_answer|{about}"
    body = {"type": "owner_answer", "prospect": person, "owner_said": said, "at": at, "origin": {"type": "owner_answer", "key": key}}
    db.execute("INSERT OR IGNORE INTO events (key, type, company, person, body, at, handler) VALUES (?,'owner_answer',?,?,?,?,?)",
               (key, company, person, json.dumps(body), at, agent))
