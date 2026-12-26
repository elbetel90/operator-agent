"""Whether a company fits, before anyone writes to it. The agent judges; code checks the judgement and records it."""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from . import events, memory, traces
from .clock import VirtualClock
from .registry import store

SAYS_LITTLE = {"name", "people", "size"}  # a card with nothing else cannot show that a company does not fit
TRIES = 3  # how often a company is given to the research agent when no decision comes back


def _card(db: sqlite3.Connection, company: str | None) -> dict[str, Any] | None:
    row = db.execute("SELECT body FROM directory WHERE company = ?", (company,)).fetchone()
    return json.loads(row["body"]) if row else None


def _contact(card: dict[str, Any], args: dict[str, Any]) -> str | None:
    people = [p["id"] for p in card.get("people", [])]
    return args.get("decides") if args.get("decides") in people else people[0] if len(people) == 1 else None


def decision(db: sqlite3.Connection, company: str | None) -> dict[str, Any] | None:
    found = memory.current(db, "prospect", ("qualification",), (company or "",))
    return json.loads(found[0]["content"]) if found else None


def _own_signs(db: sqlite3.Connection, args: dict[str, Any]) -> dict[str, Any]:
    """The signs of the product they chose. A sign may carry its product's id in front; one of another product says nothing here."""
    ids = sorted((p["id"] for p in store.entries(db, "product")), key=len, reverse=True)

    def own(signs: list[str]) -> list[str]:
        out = []
        for s in signs:
            of = next((i for i in ids if re.match(rf"{re.escape(i)}\s*[:/.|]\s*\S", s)), None)
            if of in (None, args["product"]):
                out.append(s if of is None else re.sub(r"^\s*[:/.|]\s*", "", s[len(of):]).strip())
        return list(dict.fromkeys(out))
    return {**args, "signs_met": own(args["signs_met"]), "signs_unknown": own(args["signs_unknown"])}


def problem(db: sqlite3.Connection, args: dict[str, Any], company: str | None) -> str | None:
    """Why this decision cannot stand. The agent reads it and gets another turn."""
    args = _own_signs(db, args)
    card, product = _card(db, company), store.get(db, "product", args["product"])
    if card is None:
        return "this company is not in the market directory"
    if product is None or product["status"] != "live":
        return f"there is no live product {args['product']!r}"
    known, met, unknown = {f["id"] for f in product["fit_signs"]}, set(args["signs_met"]), set(args["signs_unknown"])
    if wrong := sorted((met | unknown) - known):
        return f"{product['id']} has no fit signs {wrong}"
    if both := sorted(met & unknown):
        return f"{both} cannot be both met and unknown"
    thin = not set(card) - SAYS_LITTLE
    if not args["fit"]:
        return "the card says too little to rule this company out: list the signs you cannot see as unknown and set fit to true; we ask about them" if thin and not met else None
    if missed := sorted(known - met - unknown):
        return f"it does not fit while {missed} are not met; if you cannot see them in the card, list them as unknown"
    if not met and not thin:
        return "it does not fit when no sign is met"
    if _contact(card, args) is None:
        return f"decides must be the id of one person: {[p['id'] for p in card.get('people', [])]}"
    return None


def qualify(db: sqlite3.Connection, args: dict[str, Any], company: str | None, source: str, at: str) -> str | None:
    """Record the decision. A fit starts outreach to one person; a company that does not fit is closed with its reason."""
    args = _own_signs(db, args)
    if wrong := problem(db, args, company):
        return wrong
    old = memory.current(db, "prospect", ("qualification",), (company,))
    if old and old[0]["source"] == source:
        return "one decision for each company"
    card, contact = _card(db, company), _contact(_card(db, company), args)
    noted = {"fit": args["fit"], "product": args["product"], "signs_met": args["signs_met"], "signs_unknown": args["signs_unknown"], "reason": args["reason"]}
    memory.add(db, scope="prospect", subject=company, kind="qualification", content=json.dumps(noted), source=source, at=at, replaces=old[0]["id"] if old else None)
    if not args["fit"]:
        for p in card.get("people", []):  # nobody there gets a message from us, unless they write first
            db.execute("INSERT INTO pipeline (person, company, product, stage, updated_at) VALUES (?,?,NULL,'unfit',?) ON CONFLICT (person) DO UPDATE "
                       "SET stage = 'unfit', next_step = NULL, next_at = NULL, updated_at = excluded.updated_at WHERE stage IN ('found', 'qualified')", (p["id"], company, at))
        return None
    if not old:  # what the directory says is our first knowledge of them
        for name, value in card.items():
            if name not in ("name", "people"):
                memory.add(db, scope="prospect", subject=company, kind="fact", content=f"{name}: {value}", source=f"directory:{company}", at=at, confidence="listed")
    who = next(p for p in card["people"] if p["id"] == contact)
    if not memory.current(db, "prospect", ("fact",), (contact,)):
        memory.add(db, scope="prospect", subject=contact, kind="fact", content=f"{who.get('name', contact)}, {who.get('role', 'role unknown')}, at {card.get('name', company)}",
                   source=f"directory:{company}", at=at, confidence="listed")
    done = db.execute("INSERT INTO pipeline (person, company, product, stage, next_step, updated_at) VALUES (?,?,?,'qualified','first_message',?) ON CONFLICT (person) DO UPDATE "
                      "SET stage = 'qualified', product = excluded.product, next_step = excluded.next_step, updated_at = excluded.updated_at WHERE stage IN ('found', 'unfit')",
                      (contact, company, args["product"], at))
    db.execute("UPDATE pipeline SET product = ? WHERE company = ? AND product IS NULL", (args["product"], company))  # who wrote to us before this decision
    if done.rowcount:  # somebody we already talk to needs no first message
        events.ingest(db, {"type": "qualified", "prospect": contact, "key": f"qualified|{contact}"}, at)
    return None


def _ask(db: sqlite3.Connection, company: str, at: str) -> bool:
    """Give one company to the research agent, unless it is decided, waiting, or was tried often enough."""
    if decision(db, company) or db.execute("SELECT 1 FROM pipeline WHERE company = ?", (company,)).fetchone():
        return False
    past = db.execute("SELECT status FROM events WHERE type = 'new_prospect' AND company = ?", (company,)).fetchall()
    if len(past) >= TRIES or any(r["status"] in ("new", "running") for r in past):
        return False
    return events.ingest(db, {"type": "new_prospect", "company": company, "key": f"new_prospect|{company}|{len(past) + 1}"}, at) is not None


def search(db: sqlite3.Connection, query: str, at: str) -> str | None:
    """Every listed company that matches a word of the query and that nobody has looked at yet."""
    words = [w for w in re.findall(r"\w+", query.lower()) if len(w) > 2]
    rows = db.execute("SELECT company, body FROM directory ORDER BY company").fetchall()
    found = [r["company"] for r in rows if any(w in r["body"].lower() for w in words)]
    return None if [c for c in found if _ask(db, c, at)] else "no company there that is new to us"


def sweep(db: sqlite3.Connection, clock: VirtualClock) -> list[str]:
    """Listed companies with no decision. One the agent never decided on is reported once and left alone."""
    companies = [r["company"] for r in db.execute("SELECT company FROM directory ORDER BY company").fetchall()]
    asked = [c for c in companies if _ask(db, c, clock.iso())]
    for r in db.execute("SELECT company FROM events WHERE type = 'new_prospect' GROUP BY company HAVING COUNT(*) >= ? AND SUM(status IN ('new', 'running')) = 0", (TRIES,)).fetchall():
        if decision(db, r["company"]) is None and not db.execute("SELECT 1 FROM pipeline WHERE company = ?", (r["company"],)).fetchone() \
                and events.ingest(db, {"type": "not_qualified", "company": r["company"], "key": f"not_qualified|{r['company']}"}, clock.iso(), arrived=False):
            db.execute("UPDATE events SET status = 'done', handler = 'code', arrived = 1 WHERE key = ?", (f"not_qualified|{r['company']}",))
            traces.write(db, clock.now(), outcome="not_qualified", company=r["company"], why=f"no usable decision in {TRIES} tries", tell=True)
    return asked


def wrong_fits(db: sqlite3.Connection, allowed: dict[str, list[str]]) -> dict[str, str]:
    """Decisions that differ from what the simulated market allows. For the checks: `allowed` never enters the system."""
    out = {}
    for company, fits in allowed.items():
        d = decision(db, company)
        if d is None and db.execute("SELECT 1 FROM memory WHERE kind = 'qualification' AND subject = ? AND forgotten_at IS NOT NULL", (company,)).fetchone():
            continue  # decided, and forgotten on request
        if d is None:
            out[company] = "not decided"
        elif d["fit"] != bool(fits) or d["fit"] and d["product"] not in fits:
            out[company] = f"{'fit for ' + d['product'] if d['fit'] else 'no fit'}, but it {'fits ' + ' or '.join(fits) if fits else 'fits nothing'}: {d['reason']}"
    return out
