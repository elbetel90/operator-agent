"""The lead's side of the work: progress toward the goal, questions to the owner's people, forecasts and notices.

Code counts and scores. The lead explains and decides what to do next, and cannot report other numbers.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from . import calls, events, memory, people, traces
from .clock import VirtualClock, parse_time
from .registry import store

ANSWER_IN = timedelta(days=1)  # how long a first message waits for the owner's people
CHECKED = "|checked"
A_SENTENCE = 5  # words; two short answers such as "no" may well be alike
START, FIRST_PLAN = "discovery_due|start", "plan_due|0"


def _iso(t: datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


def _owner(db: sqlite3.Connection) -> dict[str, Any] | None:
    return next(iter(store.entries(db, "owner")), None)


def running(db: sqlite3.Connection) -> bool:
    """The campaign has been started by a heartbeat, with an owner who can be reached."""
    return db.execute("SELECT 1 FROM events WHERE key = ?", (FIRST_PLAN,)).fetchone() is not None


def _start(db: sqlite3.Connection) -> datetime:
    row = db.execute("SELECT at FROM events WHERE key = ?", (FIRST_PLAN,)).fetchone()
    return parse_time(row["at"] if row else db.execute("SELECT MIN(effective_at) FROM entries").fetchone()[0])


# Progress

def progress(db: sqlite3.Connection, now: datetime) -> dict[str, Any] | None:
    owner = _owner(db)
    if owner is None:
        return None
    goal, booked = owner["goal"], calls.counted(db)
    weeks = int((now - _start(db)) / timedelta(days=7))
    due = goal["target"] if weeks >= goal["weeks"] else goal["path"][weeks - 1] if weeks else 0
    good = [c for c in booked if not c["missing"]]
    return {"measure": goal["measure"], "target": goal["target"], "weeks_done": min(weeks, goal["weeks"]), "weeks": goal["weeks"], "count": len(good), "due_by_now": due,
            "at_risk": len(good) < due, "not_counted": [c for c in booked if c["missing"]],
            "pilots": db.execute("SELECT COUNT(*) FROM outbox WHERE kind = 'pilot_order' AND status = 'sent'").fetchone()[0]}


def in_words(p: dict[str, Any]) -> str:
    out = [f"{p['measure'].capitalize()}: {p['count']} of {p['target']}. After {p['weeks_done']} of {p['weeks']} weeks the plan was {p['due_by_now']}.",
           "The goal is at risk." if p["at_risk"] else "The goal is on course.", f"Pilots ordered: {p['pilots']}."]
    out += [f"Booked but not counted: {c['person']}, not shown yet: {', '.join(c['missing'])}." for c in p["not_counted"]]
    return " ".join(out)


def report_problem(db: sqlite3.Connection, args: dict[str, Any], now: datetime) -> str | None:
    p = progress(db, now)
    if p and p["at_risk"] and not args["at_risk"]:
        return "the counts show the goal at risk: set at_risk to true, give the reason and say what you will change"
    return None


# Questions to the owner's people

def _plain(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


def questions(db: sqlite3.Connection) -> list[dict[str, Any]]:
    """What we asked, whom, and what they said."""
    said = {b.get("question"): b for r in db.execute("SELECT body FROM events WHERE type = 'people_answer' AND status != 'ignored'") if (b := json.loads(r["body"]))}
    rows = db.execute("SELECT * FROM outbox WHERE kind = 'question' AND status != 'refused' ORDER BY id").fetchall()
    return [{"key": r["key"], "to": json.loads(r["body"])["to"], "question": r["text"], "at": r["at"], "answer": said.get(r["key"], {}).get("text"), "by": said.get(r["key"], {}).get("by")} for r in rows]


# Words that may speak against an order. Wide on purpose: when one is there the agent weighs the answer, and only without any is it settled.
_MAY_OBJECT = re.compile(
    r"\b(?:no|not|never|nobody|none|nor|\w+n[o']t|unless|if|until|till|wait\w*|hold|pause\w*|later|earliest|instead|postpone\w*|delay\w*|full\w*|busy|booked|first|must|needs?|requires?|only|but|however|except|"
    r"reject\w*|refus\w*|declin\w*|impossible|unavailable|unlikely|unsure|unclear|doubt\w*|problem\w*|risk\w*|bad|too|tight|hard|closed|holidays?|sorry|maybe|perhaps|depends?|cancel\w*|ask me|tell me|check with)\b"
    r"|\bstop (?:the|this|that|it|all|any|taking|work\w*|orders?)\b|(?<!look )\bafter (?:the|that|\w+day|week|\w+ week)\b|\bbefore (?:you|we|it)\b", re.I)
_A_START = re.compile(r"\bweek[- ]?\d+|\b(?:mon|tues|wednes|thurs|fri|satur|sun)day\b|\b(?:january|february|march|april|may|june|july|august|september|october|november|december)\b|\b(?:next|following) (?:week|month)\b", re.I)


_ASKS_FOR_A_NO = re.compile(r"\b(?:against|anything|any (?:reason|objection|problem|concern)s?|object|wrong)\b", re.I)  # a yes to such a question is an objection


def unopposed(db: sqlite3.Connection, event: str | None) -> bool:
    """The check an order waited for is made: everybody asked has answered, and nothing in the answers could speak against it."""
    if not event or not event.endswith(CHECKED):
        return False
    asked = [q for q in questions(db) if q["key"].rpartition("|")[0] == f"question|{event.removesuffix(CHECKED)}"]
    said = lambda t: {re.sub(r"[- ]", "", m.lower()) for m in _A_START.findall(t)}  # noqa: E731
    return bool(asked) and all(q["answer"] and not _MAY_OBJECT.search(q["answer"]) and said(q["answer"]) <= said(q["question"])
                               and not (_ASKS_FOR_A_NO.search(q["question"]) and re.search(r"\byes\b", q["answer"], re.I)) for q in asked)


FOR_AN_ORDER = "question|pilot_agreed|"  # an order waits for the answer, so somebody waits for us


def go_on(db: sqlite3.Connection, now: datetime, at: str) -> list[str]:
    """An order that waited for a check goes back to its agent: everybody asked has answered, or has had the time to."""
    out, open_ = [], {}
    for q in questions(db):
        if q["key"].startswith(FOR_AN_ORDER):
            open_.setdefault(q["key"].removeprefix("question|").rpartition("|")[0], []).append(q)
    for key, asked in open_.items():
        silent = [q["to"] for q in asked if q["answer"] is None and parse_time(q["at"]) + ANSWER_IN > now]
        order = db.execute("SELECT person FROM events WHERE key = ?", (key,)).fetchone()
        if not silent and order and events.ingest(db, {"type": "pilot_agreed", "prospect": order["person"], "key": f"{key}{CHECKED}", "note": "You asked about this order before you placed it. " + (
                "Everybody has answered and nobody said anything against it, so the check is made: place the order now." if unopposed(db, f"{key}{CHECKED}") else "The answers show what came back.")}, at):
            out.append(key)
    return out


def enough(db: sqlite3.Connection, key: str, to: str) -> str | None:
    """Why this question is not worth asking: whoever answers it said the same to the last two questions of this round. A new round starts with a clean slate."""
    asked = [q for q in questions(db) if q["key"].rpartition("|")[0] == key.rpartition("|")[0]]
    who = next((q["by"] for q in reversed(asked) if q["to"] == to and q["by"]), to)  # somebody else may answer for them
    last = [_plain(q["answer"]) for q in asked if q["answer"] and (q["by"] or q["to"]) == who][-2:]
    if len(last) == 2 and last[0] == last[1] and len(last[0].split()) >= A_SENTENCE:
        return f"{who} gave the same answer twice, so more questions bring nothing new now"
    return None


_EXAMPLES = re.compile(r"\b(?:for example|for instance|such as|including|e\.g\.)|\b(?:beyond|besides|except for) [^,?]+,[^,?]+,", re.I)


def ask_problem(db: sqlite3.Connection, args: dict[str, Any], about: str | None = None) -> str | None:
    if about and about.endswith(CHECKED):
        return "you asked about this order already: place it, or hand it to the owner when an answer speaks against it or none came"
    owner = _owner(db)
    ids = [p["id"] for p in owner["people"]] if owner else []
    if args["person"] not in ids:
        return f"person must be one of the owner's people: {ids}"
    if about and about.startswith("discovery_due") and _EXAMPLES.search(args["question"]):
        return "this question names examples, and people answer the example and leave out what we did not think of: ask about the one topic in one short sentence, and put another topic in its own question"
    if any((q["to"] == args["person"] or q["answer"]) and _plain(q["question"]) == _plain(args["question"]) for q in questions(db)):
        return "you asked this already"
    return None


def rule_entry(db: sqlite3.Connection, args: dict[str, Any], source: str) -> dict[str, Any]:
    rules, owner = store.entries(db, "rule"), _owner(db)
    slug = "-".join(re.findall(r"[a-z0-9]+", args["text"].lower())[:5])
    number = max((r["number"] for r in rules), default=0) + 1
    check = args.get("check") or {"kind": "advice"}
    if check["kind"] == "frequency":
        check = people.whole_frequency(check, [r["check"] for r in rules])
    return {"id": f"{slug}-{number}", "number": number, "text": args["text"], "owner": owner["id"], "scope": "business",
            "check": check, "source": f"said by {args['said_by']}, {source}"}


def rule_problem(db: sqlite3.Connection, args: dict[str, Any]) -> str | None:
    if running(db) and not any(q["to"] == args["said_by"] and q["answer"] for q in questions(db)):
        return f"{args['said_by']} has told us nothing: a rule comes from an answer of the owner's people"
    if any(_plain(r["text"]) == _plain(args["text"]) for r in store.entries(db, "rule")):
        return "that is a rule already"
    if any(_plain(json.loads(r["body"]).get("text") or "") == _plain(args["text"]) for r in db.execute("SELECT body FROM outbox WHERE kind = 'propose_rule'")):
        return "the owner has this rule to decide on, or has decided on it"
    return "; ".join(store.faults(db, "rule", rule_entry(db, args, "check"))) or None


def not_ready(db: sqlite3.Connection, now: datetime) -> str | None:
    """Why the first outreach has to wait: the owner's people come first, and so does a forecast."""
    if not running(db):
        return None
    busy = db.execute("SELECT 1 FROM events WHERE status IN ('new', 'running') AND (key IN (?, ?) OR type = 'people_answer')", (START, FIRST_PLAN)).fetchone()
    if busy or any(q["answer"] is None and parse_time(q["at"]) + ANSWER_IN > now for q in questions(db)):
        return "the owner's people are asked about their rules first"
    return None


# Forecasts

def _count(sql: str):
    return lambda db, since, until: db.execute(sql, (since, until)).fetchone()[0]


MEASURES = {
    "replies": _count("SELECT COUNT(*) FROM messages WHERE direction = 'in' AND at > ? AND at <= ?"),
    "people_who_reply": _count("SELECT COUNT(DISTINCT person) FROM messages WHERE direction = 'in' AND at > ? AND at <= ?"),
    "first_messages_sent": _count("SELECT COUNT(*) FROM outbox WHERE kind = 'first_message' AND status = 'sent' AND sent_at > ? AND sent_at <= ?"),
    "calls_booked": _count("SELECT COUNT(*) FROM outbox WHERE kind = 'call' AND status = 'sent' AND sent_at > ? AND sent_at <= ?"),
    "qualified_calls": lambda db, since, until: sum(not c["missing"] and since < c["sent_at"] <= until for c in calls.counted(db)),
    "pilots_ordered": _count("SELECT COUNT(*) FROM outbox WHERE kind = 'pilot_order' AND status = 'sent' AND sent_at > ? AND sent_at <= ?"),
    "opt_outs": _count("SELECT COUNT(*) FROM memory WHERE kind = 'optout' AND at > ? AND at <= ?"),
}


def _forecasts(db: sqlite3.Connection, status: str) -> list[dict[str, Any]]:
    return [{**r, **json.loads(r["content"])} for r in memory.current(db, "work", ("forecast",), status=status)]


def forecast_problem(db: sqlite3.Connection, args: dict[str, Any], now: datetime) -> str | None:
    if parse_time(args["due"]) <= now:
        return "a forecast is about a time still to come"
    if any(f["measure"] == args["measure"] and parse_time(f["due_at"]) == parse_time(args["due"]) for f in _forecasts(db, "open")):
        return "you have a forecast for this already"
    return None


def record_forecast(db: sqlite3.Connection, args: dict[str, Any], source: str, at: str) -> None:
    memory.add(db, scope="work", subject="forecasts", kind="forecast", content=json.dumps({"measure": args["measure"], "expected": args["expected"]}), status="open",
               due_at=_iso(parse_time(args["due"])), source=source, at=at)


def _missed(expected: float, actual: float) -> bool:
    return abs(actual - expected) > max(1, 0.25 * expected)


def score(db: sqlite3.Connection, clock: VirtualClock) -> int:
    """Compare each due forecast with what happened. A miss becomes a lesson that the next plan has to name."""
    due = [f for f in _forecasts(db, "open") if parse_time(f["due_at"]) <= clock.now()]
    for f in due:
        actual = MEASURES[f["measure"]](db, f["at"], f["due_at"])
        missed, name = _missed(f["expected"], actual), f["measure"].replace("_", " ")
        id = memory.add(db, scope="work", subject="forecasts", kind="forecast", status="scored", source=f["source"], at=clock.iso(), due_at=f["due_at"], replaces=f["id"],
                        content=json.dumps({"measure": f["measure"], "expected": f["expected"], "actual": actual, "missed": missed, "made_at": f["at"]}))
        if missed:
            memory.add(db, scope="work", subject="lessons", kind="lesson", source=f"forecast:{id}", at=clock.iso(), content=f"We expected {f['expected']:g} {name} from "
                       f"{f['at'][:10]} to {f['due_at'][:10]} and got {actual}. What was tried in that time brings {'less' if actual < f['expected'] else 'more'} than we thought.")
        events.ingest(db, {"type": "forecast_due", "key": f"forecast_due|{id}", "note": f"You expected {f['expected']:g} {name}. It was {actual}. {'That is a miss.' if missed else 'That is close enough.'}"}, clock.iso())
        traces.write(db, clock.now(), outcome="forecast_scored", measure=f["measure"], expected=f["expected"], actual=actual, missed=missed)
    return len(due)


def plan_problem(db: sqlite3.Connection, args: dict[str, Any], tools: set[str]) -> str | None:
    if not running(db):
        return None
    if "record_forecast" not in tools and not _forecasts(db, "open"):
        return "a plan needs a forecast: call record_forecast in the same answer"
    plan = memory.current(db, "work", ("plan",), ("plan",))
    fresh = [r["id"] for r in memory.current(db, "work", ("lesson",)) if r["source"].startswith("forecast:") and (not plan or r["id"] > plan[0]["id"])]
    if fresh and not set(fresh) & set(args.get("lessons_used", [])):
        return f"a forecast was wrong since your last plan: change the plan and name the lesson in lessons_used, one of {fresh}"
    return None


# What the clock brings

def sweep(db: sqlite3.Connection, clock: VirtualClock) -> list[str]:
    """Start what is due for the lead, and for whoever made a promise."""
    now, at, begun = clock.now(), clock.iso(), []
    owner = _owner(db)
    if owner is None:
        return begun

    def start(kind: str, key: str, **more: Any) -> None:
        if events.ingest(db, {"type": kind, "key": key, **more}, at):
            begun.append(key)
    start("discovery_due", START)
    start("plan_due", FIRST_PLAN)
    week = int((now - _start(db)) / timedelta(days=7))
    if 0 < week <= owner["goal"]["weeks"]:
        start("plan_due", f"plan_due|{week}", note=f"Week {week} of {owner['goal']['weeks']} is over." + (" The campaign has ended." if week == owner["goal"]["weeks"] else ""))
    score(db, clock)
    for c in memory.current(db, "work", ("commitment",), status="active"):
        if c["due_at"] and parse_time(c["due_at"]) - timedelta(days=1) <= now and people.may_not(db, c["subject"], "reply", frozenset()) is None:
            start("commitment_due", f"commitment_due|{c['id']}", prospect=c["subject"], note=f"Promise [{c['id']}] was due by {c['due_at']}. The open promises say what it is.")
    return begun


def notices(db: sqlite3.Connection) -> tuple[int, str] | None:
    """What was done and has to be reported, since the last notice. Our own words only, never a prospect's."""
    last = db.execute("SELECT MAX(CAST(substr(key, 8) AS INTEGER)) FROM outbox WHERE kind = 'notice'").fetchone()[0] or 0
    rows = db.execute("SELECT * FROM traces WHERE id > ? AND json_extract(body, '$.tell') = 1 ORDER BY id", (last,)).fetchall()
    lines = []
    for r in rows:
        body = json.loads(r["body"])
        about = body.get("person") or body.get("company")
        if not about and body.get("outbox"):
            o = db.execute("SELECT person, company FROM outbox WHERE id = ?", (body["outbox"],)).fetchone()
            about = o and (o["person"] or o["company"])
        if not about and r["event"]:
            e = db.execute("SELECT person, company FROM events WHERE seq = ?", (r["event"],)).fetchone()
            about = e and (e["person"] or e["company"])
        parts = [r["outcome"].replace("_", " "), (body.get("kind_of_row") or "").replace("_", " "), f"for {about}" if about else "", f"({body['guard'].replace('_', ' ')})" if body.get("guard") else "",
                 f"because: {body['reason']}" if body.get("reason") else "", str(body.get("state") or "")]
        lines.append(f"{r['at']} " + " ".join(p for p in parts if p))
    return (rows[-1]["id"], "\n".join(lines)) if rows else None


# What the lead is shown

def shown_people(db: sqlite3.Connection) -> list[tuple[str, str]]:
    owner = _owner(db)
    return [(f"{p['id']}: {p['role']}" + (f", knows {', '.join(p['knows'])}" if p.get("knows") else ""), owner["ref"]) for p in owner["people"]] if owner else []


def shown_forecasts(db: sqlite3.Connection) -> list[tuple[str, str]]:
    out = [(f"Open: {f['expected']:g} {f['measure']} by {f['due_at']}", f"memory:{f['id']}") for f in _forecasts(db, "open")]
    return out + [(f"Scored: expected {f['expected']:g} {f['measure']}, got {f['actual']}{', a miss' if f['missed'] else ''}", f"memory:{f['id']}") for f in _forecasts(db, "scored")[:6]]
