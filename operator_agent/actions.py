"""Carry out the actions that change only our own records. Messages and orders go through the outbox instead."""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from . import calls, events, lead, memory, people, pilots, research, signals
from .clock import parse_time
from .registry import store

FIRST = ("record_optout", "record_decline", "record_slow_down")  # done before anything else in a step
APPLIES = {*FIRST, "handoff_owner", "request_discount", "propose_rule", "contact_referred", "schedule_followup", "close_commitment", "write_plan",
           "qualify", "search_market", "record_answer", "agree_pilot", "assign", "record_forecast", "ask_owner_people", "report_owner", "book_call", "block_company"}
OWN_ROW = ("ask_owner_people", "report_owner", "book_call")  # they leave through the outbox, which applies the tier
PASSED_ON = ("handoff_owner", "request_discount", "contact_referred", "agree_pilot")  # what makes "I passed this on" true
ABOUT_A_PERSON = {*FIRST, "handoff_owner", "request_discount", "contact_referred", "schedule_followup", "close_commitment", "record_answer", "agree_pilot", "book_call"}


def _slug(text: str, most: int = 5) -> str:
    return "-".join(re.findall(r"[a-z0-9]+", text.lower())[:most])


def problem(db: sqlite3.Connection, tool: str, args: dict[str, Any], *, person: str | None, company: str | None, at: str, tools: set[str], reply: str = "", event: str | None = None) -> str | None:
    """What our records say against an action, told to the agent while it can still correct it."""
    now = parse_time(at)
    checks = {"record_optout": lambda: _not_theirs(db, args["their_words"], person, company), "qualify": lambda: research.problem(db, args, company), "book_call": lambda: calls.problem(db, args, person, company, now),
              "record_answer": lambda: calls.answer_problem(db, args, person), "agree_pilot": lambda: pilots.problem(db, args, person, company, now, reply),
              "report_owner": lambda: lead.report_problem(db, args, now), "ask_owner_people": lambda: lead.ask_problem(db, args, event),
              "propose_rule": lambda: lead.rule_problem(db, args), "record_forecast": lambda: lead.forecast_problem(db, args, now),
              "write_plan": lambda: lead.plan_problem(db, args, tools), "assign": lambda: _no_agent(db, args["agent"])}
    return checks[tool]() if tool in checks else None


def _not_theirs(db: sqlite3.Connection, words: str, person: str | None, company: str | None) -> str | None:
    card = db.execute("SELECT body FROM directory WHERE company = ?", (company,)).fetchone()
    others = [n for p in (json.loads(card["body"]).get("people", []) if card else []) if p["id"] != person and (n := str(p.get("name") or "").split(" ")[0])]
    return "these words are about a colleague, and the person who writes has not asked us to stop: answer them" if signals.of_somebody_else(words, others) else None


def _no_agent(db: sqlite3.Connection, id: str) -> str | None:
    known = [a["id"] for a in store.entries(db, "agent") if not a.get("abstract") and events.FALLBACK not in a["triggers"]]
    return None if id in known else f"agent must be one of {known}"


def _event_of(db: sqlite3.Connection, source: str) -> sqlite3.Row:
    """The event of the step an action came from."""
    return db.execute("SELECT e.* FROM events e JOIN traces t ON t.event = e.seq WHERE t.id = ?", (int(source.partition(":")[2]),)).fetchone()  # "trace:7"


def apply(db: sqlite3.Connection, outbox: Any, tool: str, args: dict[str, Any], *, agent: str, person: str | None,
          company: str | None, source: str, at: str) -> str | None:
    """Do it now. Returns why it could not be done, if so."""
    if tool in ABOUT_A_PERSON and not person:
        return "this step is not about a person"
    if tool == "record_optout":
        people.record_optout(db, person, source, at)
        outbox.cancel(db, person, "opt_out", "they asked us to stop writing")
        outbox.stopped_for(db, person, args["their_words"], source)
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
        done = store.put(db, "rule", lead.rule_entry(db, args, source), at=at, source=source)
        if done.ok:
            outbox.recheck(db)
        return "; ".join(done.errors) or None
    elif tool == "contact_referred":
        card = db.execute("SELECT body FROM directory WHERE company = ?", (company,)).fetchone()
        listed = [p["id"] for p in json.loads(card["body"]).get("people", []) if str(p.get("name", "")).lower() == args["name"].strip().lower()] if card else []
        new = listed[0] if listed else f"{company}/{_slug(args['name'], 3)}"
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
    elif tool == "record_answer":
        calls.record_answer(db, args, person, company, source, at)
    elif tool == "agree_pilot":
        pilots.agree(db, args, person, company, source, at)
    elif tool == "record_forecast":
        lead.record_forecast(db, args, source, at)
    elif tool == "assign":
        e = _event_of(db, source)
        db.execute("INSERT OR IGNORE INTO events (key, type, company, person, body, at, handler) VALUES (?,?,?,?,?,?,?)",
                   (f"assigned|{args['agent']}|{e['key']}", e["type"], e["company"], e["person"], json.dumps({**json.loads(e["body"]), "note": args["why"]}), at, args["agent"]))
    elif tool in ("ask_owner_people", "report_owner", "book_call"):
        return outbox.tell_outside(db, tool, args, agent=agent, person=person, company=company, event=_event_of(db, source), trace=int(source.partition(":")[2]))
    elif tool == "block_company":  # reached only once the owner has said that all of them are meant
        people.block_company(db, outbox, company, source, at)
    elif tool == "search_market":
        return research.search(db, args["query"], at)
    elif tool == "write_plan":
        old = memory.current(db, "work", ("plan",), ("plan",))
        memory.add(db, scope="work", subject="plan", kind="plan", content=json.dumps(args), source=source, at=at, replaces=old[0]["id"] if old else None)
    return None


def tell_agent(db: sqlite3.Connection, agent: str, person: str | None, company: str | None, about: str, said: str, at: str, name: str = "owner_said") -> None:
    """Wake the agent that asked, with the answer."""
    key = f"owner_answer|{about}"
    body = {"type": "owner_answer", "prospect": person, name: said, "at": at, "origin": {"type": "owner_answer", "key": key}}
    db.execute("INSERT OR IGNORE INTO events (key, type, company, person, body, at, handler) VALUES (?,'owner_answer',?,?,?,?,?)",
               (key, company, person, json.dumps(body), at, agent))
