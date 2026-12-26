"""From a yes to a placed order and its progress. The terms are ours: the price we quoted and the scope they agreed to."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from . import calls, claims, events, memory, policy, prices, traces
from .clock import VirtualClock, parse_time
from .db import Database
from .registry import store
from .services import ServiceError, Services

FINAL = ("live", "done", "failed")  # Factory contract v1; "done" is for work the owner delivers
GOING_WELL = ("building", "live", "done")
WORTH_TELLING = ("building", *FINAL)  # the other states change nothing for the customer
PERIODS = {"day": 1, "week": 7, "month": 30}


_ORDERS = re.compile(r"\b(?:order|buy|purchase|sign up for|go ahead with)\b", re.I)


def _ordered_unasked(db: sqlite3.Connection, product: dict[str, Any], words: str) -> bool:
    """Their own words order what the first price is for, and the owner lets us take that at the price in force."""
    return bool(calls.first_words(db, "order_at_price_in_force") and _ORDERS.search(words) and not calls._NO.search(words)
                and any(w.lower() in words.lower() for w in product["prices"][0]["words"]))


_WANTS_MORE = re.compile(r"\?|\b(?:no|not|never|\w+n't|cannot|but|cancel\w*|chang\w*|instead|stop|wait|hold|later|earlier|sooner|delay\w*|postpone\w*|discount\w*|cheaper|lower|less|problem\w*|wrong|mistake|also|another|more|"
                         r"add|extra|call|please|can|could|would|send|need\w*|when|until|unless|if)\b", re.I)
_FIGURE = re.compile(r"\d[\d,.:]*|\b(?:mon|tues|wednes|thurs|fri|satur|sun)day\b", re.I)
_FROM_BEFORE = re.compile(r"\balready (?:has|have|had|got) (?:an?|one|your|the) (?:[\w-]+ ){0,3}?order\b|\border (?:[\w-]+ ){0,3}?already\b|\b(?:second|another|duplicate) (?:one|order)\b", re.I)
_START = re.compile(r"\bdates?\b", re.I)
_LIKE = re.compile(r"\bwritten like (\S+?)[.,;]?(?:\s|$)")


def asked_fields(product: dict[str, Any]) -> list[str]:
    """What the channel wants to hear from the customer, and not from us."""
    return [n for n, says in product["channel"].get("fields", {}).items() if _LIKE.search(says)]


def fields(db: sqlite3.Connection, person: str | None, company: str | None) -> dict[str, str]:
    """What the delivery channel wants to know, found in the agreed scope or in their own words by the example its entry gives, such as "written like week-2"."""
    terms = memory.current(db, "work", ("signed_terms",), (company or "",), "active")
    if not terms:
        return {}
    agreed = json.loads(terms[0]["content"])
    product = store.get(db, "product", agreed["product"])
    texts, out = [agreed.get("scope") or "", *(r["text"] for r in db.execute("SELECT text FROM messages WHERE person = ? AND direction = 'in' ORDER BY rowid", (person,)))], {}
    for name, says in (product["channel"].get("fields", {}) if product else {}).items():
        if like := _LIKE.search(says):
            parts = re.findall(r"[a-zA-Z]+|\d+|[^a-zA-Z\d]+", like[1])
            shape = re.compile(r"\b" + "".join(r"(\d+)" if p.isdigit() else re.escape(p) if p.isalpha() else r"[\s-]?" for p in parts) + r"\b", re.I)
            def written(found: re.Match[str], parts: list[str] = parts) -> str:
                numbers = iter(found.groups())
                return "".join(next(numbers) if p.isdigit() else p for p in parts)
            scope, theirs = ({written(m) for t in part for m in shape.finditer(t)} for part in (texts[:1], texts[1:]))
            if len(scope or theirs) == 1:  # with two different ones somebody has to say which
                out[name] = next(iter(scope or theirs))
    return out


def ready_to_go_on(db: sqlite3.Connection, row: sqlite3.Row) -> str | None:
    """An agreed order nobody was asked about yet, for which we know every field that has an example. Returns what we know."""
    if row["type"] != "pilot_agreed" or row["key"].endswith("|checked"):
        return None
    lead = db.execute("SELECT product FROM pipeline WHERE person = ?", (row["person"],)).fetchone()
    product = store.get(db, "product", lead["product"]) if lead and lead["product"] else None
    wanted = [n for n, says in (product["channel"].get("fields", {}) if product else {}).items() if _LIKE.search(says)]
    known = fields(db, row["person"], row["company"])
    return ", ".join(f"{n} is {known[n]}, in their own words" for n in wanted) if wanted and all(n in known for n in wanted) else None


def nothing_open(db: sqlite3.Connection, person: str | None, company: str | None) -> bool:
    """Their order is in work and their call is booked, we have answered, and what they wrote since asks for nothing and brings no new figure or day.
    The next thing they hear is news of the order. Saying the same again would only repeat it."""
    terms, new = memory.current(db, "work", ("signed_terms",), (company or "",), "active"), calls.unanswered(db, person)
    before = [r["text"] for r in db.execute("SELECT text FROM messages WHERE person = ? ORDER BY rowid", (person,))][:-len(new) or None]
    if not terms or not calls.standing(db, person) or not new or not before or not db.execute("SELECT 1 FROM messages WHERE person = ? AND direction = 'out'", (person,)).fetchone():
        return False
    figures = lambda texts: {m.lower().replace(",", "").rstrip(".:") for t in texts for m in _FIGURE.findall(t)}  # noqa: E731
    return not any(_WANTS_MORE.search(t) for t in new) and figures(new) <= figures([*before, terms[0]["content"]])


def just_taken(db: sqlite3.Connection, person: str | None, company: str | None) -> bool:
    """Their order is taken, and no message of ours has reached them since, so they have not heard of it."""
    terms = memory.current(db, "work", ("signed_terms",), (company or "",), "active")
    return bool(terms) and not db.execute("SELECT 1 FROM outbox WHERE person = ? AND kind IN ('reply', 'update') AND status IN ('sent', 'sending') AND sent_at >= ?", (person, terms[0]["at"])).fetchone()


def as_old(reply: str) -> list[str]:
    """Sentences that speak of their new order as one from before, or of a second one."""
    return [s for s in claims.sentences(reply) if _FROM_BEFORE.search(s)]


def answered_before(db: sqlite3.Connection, person: str | None) -> bool:
    """The owner has them, and what they say now only repeats a need that our last message said no to."""
    row = db.execute("SELECT stage, product FROM pipeline WHERE person = ?", (person,)).fetchone()
    last = db.execute("SELECT text FROM messages WHERE person = ? AND direction = 'out' ORDER BY rowid DESC LIMIT 1", (person,)).fetchone()
    live = [p for p in store.entries(db, "product") if p["status"] == "live" and row and row["product"] in (None, p["id"])]
    new = calls.unanswered(db, person)
    return bool(row and row["stage"] == "handed_to_owner" and last and new) and all(claims.refused_need([t.rstrip(" .!?") + "?"], last["text"], live) for t in new)


def start_unasked(db: sqlite3.Connection, person: str | None, reply: str) -> str | None:
    """They order and name no day, and no question of our reply names what they order and its start date. People answer what a question names;
    it may reach them without the rest of the message. Returns the question to ask."""
    row = db.execute("SELECT product FROM pipeline WHERE person = ?", (person,)).fetchone()
    product = store.get(db, "product", row["product"]) if row and row["product"] else None
    called = [product["name"], *product["prices"][0]["words"]] if product else []
    questions = re.findall(r"[^.!?\n]+\?", reply)
    missing = bool(questions) and not any(_START.search(q) and (not called or any(w.lower() in q.lower() for w in called)) for q in questions) and not any(prices._DATE.search(t) or calls._A_TIME.search(t) for t in calls.unanswered(db, person))
    return f"Which start date do you want for the {product['name']} {product['prices'][0]['purpose']}?" if missing and product else None


def owed(db: sqlite3.Connection, person: str | None, company: str | None, now: datetime) -> str | None:
    """The words with which they order at the price in force, when nothing stands against taking the order now."""
    row = db.execute("SELECT product FROM pipeline WHERE person = ?", (person,)).fetchone()
    product = store.get(db, "product", row["product"]) if row and row["product"] else None
    if product is None or product["status"] != "live" or memory.current(db, "work", ("signed_terms",), (company or "",), "active") or _full(db, product, now):
        return None
    return next((s for t in calls.unanswered(db, person) for s in re.split(r"(?<=[.!?])\s+|\n+", t) if _ordered_unasked(db, product, s) and _terms(db, person, s)[0]), None)


def _terms(db: sqlite3.Connection, person: str | None, words: str = "") -> tuple[dict[str, Any] | None, str | None]:
    """What they can agree to now: the product's first price, as we last quoted it to them."""
    row = db.execute("SELECT product FROM pipeline WHERE person = ?", (person,)).fetchone()
    product = store.get(db, "product", row["product"]) if row and row["product"] else None
    if product is None or product["status"] != "live":
        return None, "there is no live product in this conversation"
    first = product["prices"][0]
    quote = next((q for q in prices.quoted_before(db, person) if (q["product"], q["purpose"]) == (product["id"], first["purpose"])), None)
    if quote is None and _ordered_unasked(db, product, words):
        return {"product": product["id"], "purpose": first["purpose"], "amount": first["amount"], "currency": first["currency"], "version": product["version"], "unquoted": True}, None
    if quote is None:
        return None, f"we have not told them the price for {first['purpose']} yet, so they cannot have agreed to it"
    if quote["amount"] != first["amount"] and quote["version"] != product["version"]:
        if _ordered_unasked(db, product, words) and policy.tier(db, ["submit_order"], company=(person or "").split("/")[0]) == "wait":  # nothing is placed before the owner's yes, and they hear the price now
            return {"product": product["id"], "purpose": first["purpose"], "amount": first["amount"], "currency": first["currency"], "version": product["version"], "unquoted": True}, None
        return None, f"we quoted {quote['amount']:g} and the price is now {first['amount']:g}: tell them first"
    return {"product": product["id"], "purpose": first["purpose"], "amount": quote["amount"], "currency": first["currency"], "version": product["version"]}, None


def _full(db: sqlite3.Connection, product: dict[str, Any], now: datetime) -> bool:
    limit = product["capacity"]
    if limit["per"] in PERIODS:
        rows = memory.current(db, "work", ("signed_terms",))
        used = [r for r in rows if r["status"] != "cancelled" and parse_time(r["at"]) > now - timedelta(days=PERIODS[limit["per"]])]
    else:
        used = memory.current(db, "work", ("signed_terms",), status="active")
    return sum(json.loads(r["content"])["product"] == product["id"] for r in used) >= limit["count"]


def problem(db: sqlite3.Connection, args: dict[str, Any], person: str | None, company: str | None, now: datetime, reply: str = "") -> str | None:
    if memory.current(db, "work", ("signed_terms",), (company or "",), "active"):
        return "this company has an order in work already"
    terms, wrong = _terms(db, person, args["their_words"])
    if wrong:
        return wrong
    if terms.get("unquoted") and f"{terms['amount']:g}" not in reply.replace(",", ""):
        return f"they have not heard the price from us: say in the reply of this same answer that the order is for {terms['amount']:g} {terms['currency']}"
    if not calls.said(db, person, args["their_words"]):
        return "their_words must be copied from the message you are answering"
    product = store.get(db, "product", terms["product"])
    if _full(db, product, now):
        return f"{product['name']} is at capacity ({product['capacity']['count']}, {product['capacity']['per'].replace('_', ' ')}): tell them it cannot start now, name no date, and use handoff_owner"
    return None


def agree(db: sqlite3.Connection, args: dict[str, Any], person: str, company: str, source: str, at: str) -> None:
    """Keep the agreed terms and start the order. A later price change does not touch them."""
    terms, _ = _terms(db, person, args["their_words"])
    terms.pop("unquoted", None)
    id = memory.add(db, scope="work", subject=company, kind="signed_terms", content=json.dumps({**terms, "scope": args["scope"]}),
                    source=source, at=at, status="active")
    if known := fields(db, person, company):  # what the channel wants and they have said stands with the terms, whether the scope repeats it or not
        db.execute("UPDATE memory SET content = ? WHERE id = ?", (json.dumps({**terms, "scope": args["scope"], "fields": known}), id))
    db.execute("UPDATE pipeline SET stage = 'pilot_agreed', next_step = 'order', next_at = NULL, updated_at = ? WHERE person = ?", (at, person))
    events.ingest(db, {"type": "pilot_agreed", "prospect": person, "key": f"pilot_agreed|{id}"}, at)


def _close(db: sqlite3.Connection, order_id: str, status: str) -> None:
    db.execute("UPDATE memory SET status = ? WHERE id = ? AND kind = 'signed_terms'", (status, int(order_id.rpartition("-")[2])))


def ordered(db: sqlite3.Connection, row: sqlite3.Row, at: str) -> None:
    db.execute("UPDATE pipeline SET stage = 'pilot_ordered', next_step = 'delivery', next_at = NULL, updated_at = ? WHERE person = ?", (at, row["person"]))


def placed(db: sqlite3.Connection, company: str | None) -> bool:
    return db.execute("SELECT 1 FROM outbox WHERE kind = 'pilot_order' AND status = 'sent' AND company = ?", (company,)).fetchone() is not None


def going_well(db: sqlite3.Connection, event: str | None) -> bool:
    """This event brings the state of an order that is placed and has not failed, so nothing about it needs the owner."""
    row = db.execute("SELECT body, company FROM events WHERE key = ? AND type = 'order_status'", (event or "",)).fetchone()
    return row is not None and json.loads(row["body"]).get("state") in GOING_WELL and placed(db, row["company"])


def not_placed(db: sqlite3.Connection, row: sqlite3.Row) -> None:
    """The order was refused, so the terms bind nobody and the place is free again."""
    _close(db, row["key"].partition("|")[2], "cancelled")


def price_moved(db: sqlite3.Connection, row: sqlite3.Row) -> str | None:
    """How the price in force differs from the one they agreed to, if it does."""
    terms = db.execute("SELECT content FROM memory WHERE id = ?", (int(row["key"].rpartition("-")[2]),)).fetchone()
    product = store.get(db, "product", row["product"]) if row["product"] else None
    if terms is None or product is None:
        return None
    now = next((x["amount"] for x in product["prices"] if x["purpose"] == json.loads(terms["content"])["purpose"]), None)
    return f"they agreed to {row['amount']:g} and the price is now {now:g}" if now is not None and now != row["amount"] else None


def correct(db: sqlite3.Connection, row: sqlite3.Row, said: str, at: str) -> None:
    """They have heard that their order is on its way, and it is not. They hear that from us."""
    order_id = row["key"].partition("|")[2]
    old = memory.current(db, "work", ("order_status",), (row["company"],))
    memory.add(db, scope="work", subject=row["company"], kind="order_status", content=f"Order {order_id}: {said}", source=f"order:{order_id}", at=at, replaces=old[0]["id"] if old else None)
    events.ingest(db, {"type": "order_status", "prospect": row["person"], "company": row["company"], "state": "not placed", "key": f"correction|{order_id}|{said}",
                       "note": f"{said} We told them the order was being placed, so correct that plainly. Name no price and no reason that is ours alone."}, at)


def track(database: Database, clock: VirtualClock, services: Services) -> None:
    """Ask for the state of every order in work, and wake the pilot agent when the customer should hear of it."""
    with database.read() as db:
        rows = [dict(r) for r in db.execute("SELECT * FROM outbox WHERE kind = 'pilot_order' AND status = 'sent' ORDER BY id")]
        rows = [r for r in rows if services.of("pilot_order", _channel(db, r["product"])) is services.orders and _open(db, r["key"].partition("|")[2])]
    for r in rows:
        order_id = r["key"].partition("|")[2]
        try:
            found = services.orders.status(order_id)
        except ServiceError:
            return  # the next heartbeat asks again
        if found is None:
            continue
        with database.write() as db:
            _reached(db, clock, r, order_id, found)


def owner_says(db: sqlite3.Connection, clock: VirtualClock, event: dict[str, Any]) -> str:
    """The state of an order that the owner carries out. No service can be asked for it, so the owner tells us."""
    order_id, state = str(event.get("order") or ""), event.get("state")
    row = db.execute("SELECT * FROM outbox WHERE kind = 'pilot_order' AND status = 'sent' AND key = ?", (f"pilot_order|{order_id}",)).fetchone()
    if event.get("channel") != "console" or row is None or state not in WORTH_TELLING or not _open(db, order_id):
        return "ignored: not from the owner's console, or no such order in work"
    _reached(db, clock, dict(row), order_id, event)
    return state


def _reached(db: sqlite3.Connection, clock: VirtualClock, r: dict[str, Any], order_id: str, found: dict[str, Any]) -> None:
    said = " ".join(x for x in (f"Order {order_id}: {found['state']}.", found.get("note"), f"Release {found['release']}." if found.get("release") else None) if x)
    old = memory.current(db, "work", ("order_status",), (r["company"],))
    if old and old[0]["content"] == said:
        return
    memory.add(db, scope="work", subject=r["company"], kind="order_status", content=said, source=f"order:{order_id}", at=clock.iso(), replaces=old[0]["id"] if old else None)
    traces.write(db, clock.now(), outcome="order_status", outbox=r["id"], order=order_id, state=found["state"], tell=found["state"] in FINAL)
    if found["state"] in FINAL:
        _close(db, order_id, "failed" if found["state"] == "failed" else "done")
    if found["state"] in WORTH_TELLING:
        events.ingest(db, {"type": "order_status", "prospect": r["person"], "company": r["company"], "state": found["state"], "key": f"order_status|{order_id}|{found['state']}"}, clock.iso())


def _channel(db: sqlite3.Connection, product: str | None) -> str | None:
    entry = store.get(db, "product", product) if product else None
    return entry["channel"]["kind"] if entry else None


def _open(db: sqlite3.Connection, order_id: str) -> bool:
    row = db.execute("SELECT status FROM memory WHERE id = ?", (int(order_id.rpartition("-")[2]),)).fetchone()
    return row is not None and row["status"] == "active"
