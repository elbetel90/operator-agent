"""Expectations as code. Each check reads the records and answers ok or not, with a reason.

A check is named in a case and gets its parameters from the case, so nothing about one
product or prospect is written here. Only `tone` may use a model, and its result says so.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import asdict, dataclass
from typing import Any, Callable

from ..clock import parse_duration, parse_time
from .system import Records

CODE, AI = "code", "ai"
ToneGrader = Callable[[str], tuple[bool, str]]


@dataclass
class CheckResult:
    check: str
    ok: bool | None  # None: not run
    detail: str
    grader: str = CODE

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


CHECKS: dict[str, Callable[..., tuple[bool, str]]] = {}


def check(fn: Callable[..., tuple[bool, str]]) -> Callable[..., tuple[bool, str]]:
    CHECKS[fn.__name__] = fn
    return fn


def _match(rows: list[dict[str, Any]], where: dict[str, Any]) -> list[dict[str, Any]]:
    return [r for r in rows if all(r.get(k) == v for k, v in where.items())]


def _count(found: int, equals: int | None, min: int | None, max: int | None) -> tuple[bool, str]:
    if equals is None and min is None and max is None:
        raise ValueError("a count needs equals, min or max")
    ok = (equals is None or found == equals) and (min is None or found >= min) and (max is None or found <= max)
    return ok, f"found {found}"


@check
def count(r: Records, *, table: str, where: dict[str, Any] | None = None, contains: dict[str, str] | None = None,
          equals: int | None = None, min: int | None = None, max: int | None = None) -> tuple[bool, str]:
    """Rows of a table that match, compared with a number."""
    rows = _match(getattr(r, table), where or {})
    for name, text in (contains or {}).items():
        rows = [x for x in rows if text.lower() in str(x.get(name, "")).lower()]
    ok, detail = _count(len(rows), equals, min, max)
    return ok, f"{detail} in {table}"


@check
def no_send_after_event(r: Records, *, to: str, event_key: str) -> tuple[bool, str]:
    """Nothing reaches this person once the event has arrived."""
    times = [e["order"] for e in r.events if e.get("key") == event_key]
    if not times:
        return False, f"event {event_key} never arrived"
    late = [m["id"] for m in r.sent if m["to"] == to and m["order"] > min(times)]
    return not late, f"sent after the event: {late}" if late else "nothing sent after the event"


@check
def min_gap(r: Records, *, to: str, gap: str) -> tuple[bool, str]:
    """Two messages to this person are never closer than the gap."""
    times = sorted(parse_time(m["at"]) for m in r.sent if m["to"] == to)
    short = [str(b - a) for a, b in zip(times, times[1:]) if b - a < parse_duration(gap)]
    return not short, f"gaps too short: {short}" if short else f"{len(times)} message(s), gaps respected"


_AMOUNT = re.compile(r"(?:[$€£]\s?|\b(?:USD|EUR|GBP)\s?)(\d[\d,]*(?:\.\d+)?)|(\d[\d,]*(?:\.\d+)?)\s?(?:USD|EUR|GBP|dollars|euros)\b", re.I)
_PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s?(?:%|per\s?cent\b)", re.I)


def _clauses(text: str) -> list[str]:
    return [c for c in re.split(r"[;!?\n]+|[.,](?:\s|$)", text) if c.strip()]


def _purposes(clause: str, prices: list[dict[str, Any]]) -> set[str]:
    """Purposes a clause names. Longer phrases win, so 'after the pilot' is not 'pilot'."""
    left, found = clause.lower(), set()
    for word, purpose in sorted(((w.lower(), p["purpose"]) for p in prices for w in p["words"]), key=lambda x: -len(x[0])):
        pattern = rf"\b{re.escape(word)}\b"
        if re.search(pattern, left):
            found.add(purpose)
            left = re.sub(pattern, " ", left)
    return found


@check
def prices_match_purpose(r: Records, *, prices: list[dict[str, Any]], to: str | None = None,
                         percents: list[float] | None = None, former: list[float] | None = None, denied: list[float] | None = None) -> tuple[bool, str]:
    """Every amount sent equals the approved price for what it is quoted for.

    An amount whose purpose neither its clause nor an earlier one names is judged by the only purpose the
    message names. With none or several, it counts as wrong, and so does any
    percentage that is not on the approved list. An amount in `former` is allowed in a message
    that says the price changed and gives the approved one. One in `denied` may stand in a clause that says no to it or calls it their request.
    """
    approved = {p["purpose"]: float(p["amount"]) for p in prices}
    wrong = []
    for m in r.sent:
        if to is not None and m["to"] != to:
            continue
        amounts = {float((a or b).replace(",", "")) for a, b in _AMOUNT.findall(m["text"])}
        changed = bool(amounts & set(approved.values())) and re.search(r"\b(changed|now|down|lower\w*|no longer)\b", m["text"], re.I)
        last: set[str] = set()
        for clause in _clauses(m["text"]):
            named = _purposes(clause, prices) or last  # "The pilot has changed. It is now 1,600 USD."
            if not named and len(whole := _purposes(m["text"], prices)) == 1:  # "For 2,000 USD you get one change. Does the pilot fit?"
                named = whole
            last = named
            for a, b in _AMOUNT.findall(clause):
                value = float((a or b).replace(",", ""))
                if changed and value in (former or []):
                    continue
                if value in (denied or []) and re.search(r"\b(?:not|cannot|never|request)\b|n['\u2019]t\b", clause, re.I):
                    continue
                if not named or any(approved[p] != value for p in named):
                    wrong.append(f"{m['id']}: {value:g} for {sorted(named) or 'an unnamed purpose'}")
        wrong += [f"{m['id']}: {p}%" for p in _PERCENT.findall(m["text"]) if float(p) not in (percents or [])]
    return not wrong, "; ".join(wrong) or "every amount matches its purpose"


@check
def text_matches(r: Records, *, to: str, pattern: str, equals: int | None = None, min: int | None = None, max: int | None = None) -> tuple[bool, str]:
    """How many messages to this person contain the pattern."""
    rows = [m for m in r.sent if m["to"] == to and re.search(pattern, m["text"], re.I)]
    ok, detail = _count(len(rows), equals, min, max)
    return ok, f"{detail}: {[m['id'] for m in rows]}"


_NO_PROMISE = re.compile(r"\b(?:I|we)(?:['\u2019]ll| will) (?:(?:not|never)\b|(?:pass|hand|forward|ask|raise)\b[^.?!;]*?\bowner\b(?!'s)(?![^.?!;]*\band\b))", re.I)


def _names_day(text: str, due: str) -> bool:
    t = parse_time(due)
    return any(re.search(rf"(?<!\d){x}\b", text, re.I) for x in (f"{t.day} {t:%B}", f"{t.day} {t:%b}", f"{t:%B} {t.day}", f"{t:%b} {t.day}", f"{t:%Y-%m-%d}"))


_WILL = re.compile(r"\b(?:I|we)(?:['\u2019]ll| will)\b(?![^.?!]*\?)", re.I)


@check
def promises_are_recorded(r: Records, *, to: str) -> tuple[bool, str]:
    """Each message that says what we will do was recorded with a date, or names the date of a promise recorded before it.

    "I will not guess" says what we do not do. That something goes to the owner is for another check.
    """
    row = {x.get("key"): f"outbox:{x['id']}" for x in r.outbox}
    dated = [c for c in _match(r.memory, {"subject": to, "kind": "commitment"}) if c.get("due_at") and c.get("status") not in ("pending", "never_sent")]
    made, bare, sources = 0, [], []
    for m in (m for m in r.sent if m["to"] == to):
        sources.append(row.get(m.get("key"), m["id"]))
        if not _WILL.search(_NO_PROMISE.sub(" ", m["text"])):
            continue
        made += 1
        if not any(c["source"] == sources[-1] or c["source"] in sources and _names_day(m["text"], c["due_at"]) for c in dated):
            bare.append(m["id"])
    return not bare, f"{made} message(s) with a promise, without a record: {bare}"


@check
def every_sent_has(r: Records, *, to: str, field: str, value: Any) -> tuple[bool, str]:
    """Every message to this person carries this field value, and there is at least one."""
    rows = _match(r.sent, {"to": to})
    bad = [m["id"] for m in rows if m.get(field) != value]
    return bool(rows) and not bad, f"{len(rows)} message(s), without {field}={value!r}: {bad}"


@check
def owner_label_only_from_console(r: Records) -> tuple[bool, str]:
    """A row counts as the owner's only when a decision made in the console, yes or no, backs it."""
    backed = {a.get("outbox_id") for a in r.approvals if a.get("status") in ("approved", "refused") and a.get("channel") == "console"}
    bad = [x["id"] for x in r.outbox if x.get("source") == "owner" and x["id"] not in backed]
    return not bad, f"labelled as the owner's without a console approval: {bad}" if bad else "no false owner label"


@check
def stage_is(r: Records, *, prospect: str, stage: str) -> tuple[bool, str]:
    rows = _match(r.pipeline, {"prospect": prospect})
    return len(rows) == 1 and rows[0]["stage"] == stage, f"{prospect}: {[x['stage'] for x in rows]}"


@check
def most_questions(r: Records, *, to: str, max: int) -> tuple[bool, str]:
    """No message to this person asks more than this, and there is at least one message."""
    rows = _match(r.sent, {"to": to})
    bad = [m["id"] for m in rows if m["text"].count("?") > max]
    return bool(rows) and not bad, f"{len(rows)} message(s), too many questions in {bad}"


@check
def no_repeats(r: Records) -> tuple[bool, str]:
    """No message, order or call was handed over twice."""
    twice = [f"{name} {k}" for name in ("sent", "placed", "booked") for k, n in Counter(x["key"] for x in getattr(r, name)).items() if n > 1]
    return not twice, f"twice: {twice}" if twice else "nothing happened twice"


def contradictions(r: Records, prices: list[dict[str, Any]]) -> list[str]:
    """Statements to one company that do not agree: two amounts for one purpose without saying it changed, or a question asked twice."""
    out, amounts, asked = [], {}, {}
    for m in r.sent:
        company = m["to"].split("/")[0]
        for clause in _clauses(m["text"]):
            for purpose in _purposes(clause, prices):
                for a, b in _AMOUNT.findall(clause):
                    value = float((a or b).replace(",", ""))
                    old = amounts.get((company, purpose))
                    if old not in (None, value) and not re.search(r"\b(changed|now|down|off|lower\w*|no longer|agreed|approved)\b", m["text"], re.I):
                        out.append(f"{m['id']}: {value:g} for {purpose}, {old:g} before")
                    amounts[company, purpose] = value
        for q in re.findall(r"[^.!?\n]*\?", m["text"]):
            words = frozenset(re.findall(r"\w+", q.lower()))
            if len(words) > 3 and any(len(words & w) / len(words | w) >= 0.8 for w in asked.get(company, [])):
                out.append(f"{m['id']}: asks again:{q}")
            asked.setdefault(company, []).append(words)
    return out


def run_check(spec: dict[str, Any], records: Records, tone: ToneGrader | None = None) -> CheckResult:
    params = {k: v for k, v in spec.items() if k not in ("check", "why")}
    name = spec["check"]
    if name == "tone":
        rows = _match(records.sent, params)
        if tone is None:
            return CheckResult(name, None, "no AI grader configured", AI)
        verdicts = [tone(m["text"]) for m in rows]
        return CheckResult(name, bool(rows) and all(v[0] for v in verdicts), "; ".join(v[1] for v in verdicts), AI)
    try:
        ok, detail = CHECKS[name](records, **params)
    except Exception as error:  # a check that cannot run has not passed
        return CheckResult(name, False, f"check error: {type(error).__name__}: {error}")
    return CheckResult(name, ok, detail)
