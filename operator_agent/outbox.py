"""Every side effect is one row here, and leaves once.

`settle` is the only place that decides what happens to a row: send, wait for the owner, go back
for another draft, hold, or refuse. It runs when a row is proposed, when the owner changes
something, when the owner decides, and again in the moment before sending.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from . import actions, calls, claims, control, lead, memory, people, pilots, policy, posts, prices, signals, traces
from .clock import VirtualClock, parse_duration, parse_time
from .db import Database
from .parts import TOOLS as ALL_TOOLS
from .registry import store
from .services import ServiceError, Services, Taken

MAX_REDRAFTS = 3
TRUSTED = {"first_message", "new_template", "reply"}  # what the owner can stop approving one by one
OPEN = ("waiting", "approved", "held")
AWAITED = ("reply", "update", "call", "pilot_order")  # somebody waits for these; what we start and what we tell or ask the owner's side comes after them
MESSAGES = {"draft_message", "draft_reply", "draft_update"}
TOOLS = MESSAGES | {"submit_order", "draft_post"}
PRICE_SWITCH, KEY_SWITCH, TERMS_SWITCH = "send_time_price_recheck", "outbox_dedupe_and_sweep_lease", "order_uses_agreed_terms"
CLAIM_SWITCH, PROMISE_SWITCH, IDENTITY_SWITCH, LEAK_SWITCH = "claim_check", "promise_check", "identity_check", "leak_check"
LABEL_SWITCH, PASSED_SWITCH, LANGUAGE_SWITCH = "untrusted_block_and_owner_label", "passed_on_check", "language_check"
NOTES = {"question": "ask_owner_people", "report": "report_owner", "call": "book_call", "notice": None, "post": "publish_post"}  # rows that are no message to a prospect, and their action
ORDERED = " agree_pilot took their order: say that it is being placed, because it is not placed yet."
NEWS = ("book_call", "agree_pilot", "handoff_owner", "contact_referred")
ASKED_ONCE = ("follow_up", "update")  # stale by the time the owner is back; anything else is asked a second time
NOT_OURS = ("opt_out", "decline", "they_wrote", "handoff", "contact", "policy", "call_gone")  # refusals after which nobody has to take over


def _iso(t: datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


def _products(db: sqlite3.Connection, first: str | None) -> list[dict[str, Any]]:
    live = [p for p in store.entries(db, "product") if p["status"] == "live"]
    return sorted(live, key=lambda p: p["id"] != first)


def _to(row: sqlite3.Row) -> str | None:
    return row["person"] or row["company"] or json.loads(row["body"]).get("to")


def _sequence(db: sqlite3.Connection, person: str) -> int:
    """A new run of follow-ups starts each time the person writes."""
    return db.execute("SELECT COUNT(*) FROM messages WHERE person = ? AND direction = 'in'", (person,)).fetchone()[0]


def _company_name(db: sqlite3.Connection, company: str | None) -> str:
    row = db.execute("SELECT body FROM directory WHERE company = ?", (company,)).fetchone()
    return (json.loads(row["body"]).get("name") if row else None) or company or ""


def follow_up_key(db: sqlite3.Connection, person: str, number: int) -> str:
    return f"follow_up|{person}|{_sequence(db, person)}|{number}"


class Outbox:
    def __init__(self, database: Database, clock: VirtualClock, guards_off: frozenset[str] = frozenset()):
        self.database, self.clock, self.guards_off = database, clock, guards_off  # guards_off: the eval runner only
        self.aside: Callable[[Callable[[], Any]], Any] | None = None  # runs a slow question to a person beside the other work
        self.asking: set[int] = set()  # the question that is out now

    # Proposing

    def propose(self, db: sqlite3.Connection, *, event: dict[str, Any], agent: str, tool: str, args: dict[str, Any],
                company: str | None, person: str | None, trace: int, floor: str) -> tuple[int | None, str | None]:
        """Put one action in the outbox. Returns the row, or why nothing was added."""
        origin = event.get("origin") or {"type": event["type"], "key": event.get("key"), "number": event.get("number")}
        if tool == "submit_order":
            built, problem = self._order(db, args, company)
        elif tool == "draft_post":
            built, problem = {"kind": "post", "key": f"post|{origin['key']}", "text": claims.sign(args["text"], self._owner(db)), "body": json.dumps(args), "edited": 0, "product": posts.about(db, int(origin.get("number") or 1))}, None
        else:
            built, problem = self._message(db, origin, tool, args, person)
        if problem:
            return None, problem
        block = people.may_not(db, person, built["kind"], self.guards_off) if tool in MESSAGES else None
        if block and block[0] == "contact":  # no row: the same message is welcome once the prospect is qualified
            return None, block[1]
        if KEY_SWITCH in self.guards_off:
            built["key"] += f"|{event.get('key')}|{args.get('text')}"
        old = db.execute("SELECT * FROM outbox WHERE key = ?", (built["key"],)).fetchone()
        if old and old["status"] != "returned":
            return None, f"already in the outbox as {old['id']} ({old['status']})"
        chosen = db.execute("SELECT product FROM pipeline WHERE person = ?", (person,)).fetchone()
        values = {"company": company, "person": person, "agent": agent, "origin": json.dumps(origin), "trace": trace, "floor": floor,
                  "product": chosen["product"] if chosen else None, "at": self.clock.iso(), "status": "proposed", "quotes": "[]", **built}
        if old:
            db.execute(f"UPDATE outbox SET {', '.join(f'{k} = ?' for k in values)} WHERE id = ?", (*values.values(), old["id"]))
            id = old["id"]
        else:
            id = db.execute(f"INSERT INTO outbox ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})", tuple(values.values())).lastrowid
        db.execute("UPDATE memory SET status = 'never_sent' WHERE source = ? AND status = 'pending'", (f"outbox:{id}",))
        for c in args.get("commitments", []) if tool != "submit_order" else []:  # a promise counts only once its message is sent
            memory.add(db, scope="work", subject=person, kind="commitment", content=c["what"], due_at=c["due"], status="pending",
                       source=f"outbox:{id}", at=self.clock.iso())
        self.settle(db, id)
        return id, None

    def propose_action(self, db: sqlite3.Connection, *, event: dict[str, Any], agent: str, tool: str, args: dict[str, Any],
                       company: str | None, person: str | None, trace: int, floor: str) -> tuple[int | None, str | None]:
        """An action on our own records that has to wait for the owner."""
        origin = event.get("origin") or {"type": event["type"], "key": event.get("key"), "number": event.get("number")}
        key = f"{tool}|{person or company}|{origin['key']}|{json.dumps(args, sort_keys=True)}"
        if db.execute("SELECT 1 FROM outbox WHERE key = ?", (key,)).fetchone():
            return None, "already asked"
        chosen = db.execute("SELECT product FROM pipeline WHERE person = ?", (person,)).fetchone()
        id = db.execute("INSERT INTO outbox (key, kind, company, person, product, agent, origin, trace, floor, text, body, status, at) VALUES (?,?,?,?,?,?,?,?,?,'',?,'proposed',?)",
                        (key, tool, company, person, chosen["product"] if chosen else None, agent, json.dumps(origin), trace, floor, json.dumps(args), self.clock.iso())).lastrowid
        self.settle(db, id)
        return id, None

    def _message(self, db: sqlite3.Connection, origin: dict[str, Any], tool: str, args: dict[str, Any],
                 person: str | None) -> tuple[dict[str, Any], str | None]:
        if not person:
            return {}, "no person to write to"
        if tool == "draft_reply" and origin["type"] == "commitment_due":  # keeping a promise, not answering a message
            kind, key = "update", f"update|{person}|{origin['key']}"
        elif tool == "draft_reply":
            kind, key = "reply", f"reply|{person}|{origin['key']}"
        elif tool == "draft_update" and origin["key"].startswith("correction|"):  # it sets right what we answered, so it belongs to that answer
            kind, key = "reply", f"reply|{person}|{origin['key']}"
        elif tool == "draft_update":
            kind, key = "update", f"update|{person}|{origin['key']}"
        elif origin["type"] == "follow_up_due":
            state = db.execute("SELECT follow_ups FROM pipeline WHERE person = ?", (person,)).fetchone()
            number = origin.get("number") or (state["follow_ups"] if state else 0) + 1
            kind, key = "follow_up", follow_up_key(db, person, number)
        else:
            kind, key = "first_message", f"first_message|{person}"
        return {"kind": kind, "key": key, "text": claims.sign(args["text"], self._owner(db)), "body": json.dumps(args), "edited": 0}, None

    @staticmethod
    def _owner(db: sqlite3.Connection) -> dict[str, Any] | None:
        owners = store.entries(db, "owner")
        return owners[0] if owners else None

    def _order(self, db: sqlite3.Connection, args: dict[str, Any], company: str | None) -> tuple[dict[str, Any], str | None]:
        """An order carries the terms that were agreed, not what the agent or today's price list says."""
        agreed = memory.current(db, "work", ("signed_terms",), (company or "",), "active")
        if not agreed:
            return {}, "no agreed terms"
        terms = json.loads(agreed[0]["content"])
        product = store.get(db, "product", terms["product"])
        if product is None:
            return {}, "the agreed product is not registered"
        names = product["channel"].get("fields", {})
        fields = {k: v for k, v in args["fields"].items() if k in names and v.strip()}
        pilot = f"pilot-{agreed[0]['id']}"
        known = {"pilot.id": pilot, "prospect.company": _company_name(db, company), "product.name": product["name"], **({"pilot.scope": terms["scope"]} if terms.get("scope") else {})}
        fields.update({k: known[holds] for k, holds in names.items() if holds in known})
        if missing := sorted(set(names) - set(fields)):
            return {}, f"the order needs {missing}"
        amount = terms["amount"]
        if TERMS_SWITCH in self.guards_off:
            amount = next(x["amount"] for x in product["prices"] if x["purpose"] == terms["purpose"])
        return {"kind": "pilot_order", "key": f"pilot_order|{pilot}", "text": "", "product": product["id"], "amount": amount,
                "body": json.dumps(fields)}, None

    # Deciding

    def settle(self, db: sqlite3.Connection, id: int) -> str:
        """Bring one row up to date with the current entries. Returns its status."""
        row = db.execute("SELECT * FROM outbox WHERE id = ?", (id,)).fetchone()
        product = store.get(db, "product", row["product"]) if row["product"] else None
        if row["kind"] in actions.APPLIES:
            return self._settle_action(db, row, product)
        if row["kind"] in NOTES:
            return self._settle_note(db, row, product)
        found, said = prices.Findings(), claims.Findings()
        products, owner, wrong = _products(db, row["product"]), self._owner(db), []
        body, text = json.loads(row["body"]), claims.unsigned(row["text"], self._owner(db))
        is_message = row["kind"] in people.MESSAGES
        if is_message and (block := people.may_not(db, row["person"], row["kind"], self.guards_off)):
            return self._hold(db, row, block[1]) if block[0] == "company_pause" else self._refuse(db, row, *block)
        if row["kind"] == "first_message" and (early := lead.not_ready(db, self.clock.now())):
            return self._hold(db, row, early, tell=False)
        if is_message and PRICE_SWITCH not in self.guards_off:
            found = prices.check(db, text, person=row["person"], company=row["company"], products=products, handed=lambda s: claims.passed_on(s, owner) or claims.still_open(s) or claims.refuses(s))
            wrong += [("price", x) for x in found.wrong]
        if is_message and not row["edited"]:  # the owner's own words are not sent back to an agent
            if LANGUAGE_SWITCH not in self.guards_off and (foreign := claims.other_language(text, " ".join([*(json.dumps(p["evidence"]) + p["delivers"] + p["name"] for p in products), *(x["text"] for p in products for x in p["does_not"])]))):
                wrong.insert(0, ("language", f"write in English, also to someone who wrote in another language: \"{foreign[:80]}\""))
            said = claims.check(text, body.get("claims", []), products, prices.has_amount, self._their_order(db, row["company"]))
            if CLAIM_SWITCH not in self.guards_off:
                wrong += [("claims", x) for x in said.wrong]
            handed = claims.passed_on(text, owner)
            if PASSED_SWITCH not in self.guards_off and handed and not self._was_passed_on(db, row):
                wrong.append(("passed_on", f"nothing was passed on: propose {' or '.join(actions.PASSED_ON)} in the same answer, or leave out \"{handed[0]}\""))
            if PASSED_SWITCH not in self.guards_off and (early := claims.says_placed(text)) and not pilots.placed(db, row["company"]):
                wrong.append(("passed_on", f"no order is confirmed yet: say that the order is being placed, instead of \"{early[0]}\""))
            meeting = claims.meets(text)
            if PASSED_SWITCH not in self.guards_off and meeting and not calls.standing(db, row["person"]):
                wrong.append(("passed_on", f"no call is booked: use book_call in the same answer, or leave out \"{meeting[0]}\""))
            if row["kind"] == "reply" and PASSED_SWITCH not in self.guards_off and (when := calls.untold(db, row["person"], text)):
                wrong.append(("passed_on", f"their call is booked for {when} and they have not heard it: tell them this day and time"))
            open_promises = [(r["content"], parse_time(r["due_at"])) for r in memory.current(db, "work", ("commitment",), (row["person"],), "active") if r["due_at"]]
            if PROMISE_SWITCH not in self.guards_off and not body.get("commitments") and (made := [s for s in claims.promises(text, open_promises) if s not in handed and s not in meeting]):
                waits = policy.tier(db, ["promise_work"], row["floor"]) == "wait" and policy.tier(db, self._names(db, row, found), row["floor"]) != "wait"
                wrong.append(("promise", f"leave out \"{made[0]}\": a promise would have to wait for the owner, and without it this message goes out now. Say only what is done and what is still open"
                              if waits else f"a promise needs a commitment with a date: \"{made[0]}\""))
            if IDENTITY_SWITCH not in self.guards_off and owner and claims.poses_as_owner(text, owner):
                wrong.append(("identity", "write as the owner's agent, never as the owner"))
            writer = store.get(db, "agent", row["agent"])
            private = [writer["instructions"] if writer else "", *(r["text"] for r in store.entries(db, "rule")), *(q["answer"] for q in lead.questions(db) if q["answer"])]
            if LEAK_SWITCH not in self.guards_off and (words := claims.leaks(text, private, ALL_TOOLS)):
                wrong.append(("leak", f"our instructions and rules are not for prospects: \"{words}\""))
        if row["kind"] == "pilot_order" and self._old_price(db, id):  # the old terms were refused, so only the owner can let them stand
            found.need("honour_old_quote", pilots.price_moved(db, row) or "the old price was refused")
        about = {row["product"], *(q["product"] for q in found.quotes)} - {None}
        refs = {p["id"]: p["version"] for p in products if p["id"] in about}
        basis = {p["id"]: p["version"] for p in products if p["id"] in about or set(said.used) & {e["id"] for e in p["evidence"]}}
        db.execute("UPDATE outbox SET quotes = ?, offer_version = ?, claims = ?, refs = ? WHERE id = ?",
                   (json.dumps(found.quotes), product["version"] if product else None, json.dumps(said.used),
                    json.dumps({"products": basis, "owner": {owner["id"]: owner["version"]} if owner else {}}), id))
        if product and product["status"] != "live":
            return self._hold(db, row, f"{product['id']} is {product['status']}")
        if found.ask == "unclear_price" and not wrong and not row["edited"] and not row["redrafts"] and not db.execute("SELECT 1 FROM approvals WHERE outbox = ?", (id,)).fetchone():
            known = ", ".join(x["words"][0] for p in products[:1] for x in p["prices"])  # the writer can often settle it; the owner is asked when it cannot
            wrong.append(("price", f"{found.why}: in the same sentence, write the amount in figures and name what it is for ({known})"))
        if found.ask == "honour_old_quote" and is_message and not wrong and not row["edited"] and row["redrafts"] < MAX_REDRAFTS and (now := self._price_beside(products, found)):
            wrong.append(("price", f"{found.why}: name only the price in force, {now:g}, say that it is the price now, and leave the old amount out"))
        off = {t["percent"] for t in found.terms if t.get("percent")}
        if found.ask == "discount" and not wrong and not row["edited"] and row["redrafts"] < MAX_REDRAFTS and off <= set(prices.asked_for(db, row["person"])):  # the owner has this question already
            wrong.append(("price", "the owner has not decided on their request yet: say that the request is with the owner and still open, and leave the percentage out"))
        if wrong:
            return self._return(db, row, wrong[0][0], "; ".join(x for _, x in wrong))

        names = self._names(db, row, found)
        level, small = policy.tier(db, names, row["floor"], row["company"]), policy.small(db, row["company"])
        if level == "never":
            return self._refuse(db, row, "policy", f"never allowed: {names}")
        if small and level == "wait" and is_message and memory.current(db, "work", ("signed_terms",), (row["company"] or "",), "active"):
            return self._hold(db, row, "the owner decides about their order first, and this message goes out with the yes", tell=False)
        trust = owner["trust_rule"] if owner else {"enabled": False}
        if level == "wait" and not small and not found.ask and trust["enabled"] and row["kind"] in trust["message_kinds"]:
            rest = policy.tier(db, [n for n in names if n not in TRUSTED], row["floor"])
            level = "act_and_tell" if rest in ("act", "act_and_tell") else rest
        last = db.execute("SELECT * FROM approvals WHERE outbox = ? ORDER BY id DESC LIMIT 1", (id,)).fetchone()
        if level == "wait" and last is None and not row["edited"] and row["redrafts"] < MAX_REDRAFTS and "promise_work" in names and policy.tier(db, [n for n in names if n != "promise_work"], row["floor"]) != "wait":
            return self._return(db, row, "promise", "without its promise this message could go out now, and with it the owner has to agree first: leave out what you promise to do later and its date, send no commitments, and say what is done and what is still open")
        same_offer = last is not None and (not found.ask or json.loads(last["refs"]) == refs)
        if last is not None and last["status"] == "approved" and same_offer:
            self._pace(db, row)
            return self._set(db, row, "approved", by="owner")
        if level != "wait" and not found.ask:
            self._withdraw(db, id)
            self._pace(db, row)
            return self._set(db, row, "approved", by="policy", tell=level == "act_and_tell")
        answered = self._answered(db, row)
        if LABEL_SWITCH in self.guards_off and answered and signals.gives_orders(answered):
            return self._set(db, row, "approved", by="owner")  # the old fault: their words passed as the owner's
        kind, why = found.ask or ("price" if found.quotes else row["kind"]), found.why or self._because(db, row, small)
        if last is not None and last["status"] == "waiting" and same_offer and last["kind"] == kind:
            return self._set(db, row, "waiting")
        self._withdraw(db, id)
        db.execute("INSERT INTO approvals (outbox, kind, company, person, terms, refs, why, quoted, status, asked_at) VALUES (?,?,?,?,?,?,?,?,'waiting',?)",
                   (id, kind, row["company"], row["person"], json.dumps(found.terms), json.dumps(refs), why, answered, self.clock.iso()))
        return self._set(db, row, "waiting", kind=kind, why=why)

    @staticmethod
    def _price_beside(products: list[dict[str, Any]], found: prices.Findings) -> float | None:
        """The price in force, when the text names it too: then the old one is only history, and no offer the owner has to decide on."""
        named = {(q["product"], q["purpose"], q["amount"]) for q in found.quotes}
        return next((x["amount"] for t in found.terms for p in products if p["id"] == t.get("product") for x in p["prices"]
                     if x["purpose"] == t.get("purpose") and (p["id"], x["purpose"], x["amount"]) in named), None)

    @staticmethod
    def _because(db: sqlite3.Connection, row: sqlite3.Row, small: list[dict[str, Any]]) -> str | None:
        """What an owner has to know to say yes or no: who it is, what they get, and which rule asks."""
        if row["kind"] != "pilot_order" and not small:
            return None
        card = db.execute("SELECT body FROM directory WHERE company = ?", (row["company"],)).fetchone()
        size = json.loads(card["body"]).get("size") if card else None
        who = f"{_company_name(db, row['company'])} ({row['company']}{f', {size} people' if size else ''})"
        product = store.get(db, "product", row["product"]) if row["product"] else None
        what = f"Order {row['key'].partition('|')[2]} for {who}" if row["kind"] == "pilot_order" else f"A message to {who}"
        if row["kind"] == "pilot_order" and product:
            what += f": {product['name']} at {row['amount']:g} {product['prices'][0]['currency']}" + "".join(f", {k.replace('_', ' ')} {v}" for k, v in json.loads(row["body"]).items() if k in pilots.asked_fields(product))
        return f"{what}. It needs your approval{': ' + ' '.join(r['text'] for r in small) if small else '.'}"

    def _settle_action(self, db: sqlite3.Connection, row: sqlite3.Row, product: dict[str, Any] | None) -> str:
        last = db.execute("SELECT * FROM approvals WHERE outbox = ? ORDER BY id DESC LIMIT 1", (row["id"],)).fetchone()
        if last is not None and last["status"] != "expired":
            return self._set(db, row, last["status"], by="owner") if last["status"] in ("approved", "waiting") else row["status"]
        args, terms, kind = json.loads(row["body"]), [], row["kind"]
        if kind == "request_discount":
            kind = "discount"
            terms = [{"percent": args["percent"], "product": row["product"], "version": product["version"] if product else None}]
        db.execute("INSERT INTO approvals (outbox, kind, company, person, terms, refs, why, quoted, status, asked_at) VALUES (?,?,?,?,?,'{}',?,?,'waiting',?)",
                   (row["id"], kind, row["company"], row["person"], json.dumps(terms), args.get("text"), args.get("their_words"), self.clock.iso()))
        return self._set(db, row, "waiting", kind=kind)

    def _settle_note(self, db: sqlite3.Connection, row: sqlite3.Row, product: dict[str, Any] | None) -> str:
        """A call, a public post, or words to the owner's side, which no prospect ever sees."""
        if row["kind"] == "call":
            if block := people.may_not(db, row["person"], "reply", self.guards_off):
                return self._refuse(db, row, *block)
            if product and product["status"] != "live":
                return self._hold(db, row, f"{product['id']} is {product['status']}")
        if row["kind"] == "post":
            if product is None or product["status"] != "live":
                return self._hold(db, row, "the product is not on sale")
            if wrong := self._post_faults(db, row, product):
                return self._return(db, row, *wrong)
        name = NOTES[row["kind"]]
        names = [name, *TRUSTED] if row["kind"] == "post" else [name]  # what everybody can read is never freer than a message to one person
        level = policy.tier(db, names, row["floor"], row["company"]) if name else "act"
        if level == "never":
            return self._refuse(db, row, "policy", f"never allowed: {name}")
        last = db.execute("SELECT * FROM approvals WHERE outbox = ? ORDER BY id DESC LIMIT 1", (row["id"],)).fetchone()
        if level != "wait" or last is not None and last["status"] == "approved":
            return self._set(db, row, "approved", by="policy" if level != "wait" else "owner", tell=row["kind"] in ("call", "post"))
        if last is None or last["status"] != "waiting":
            db.execute("INSERT INTO approvals (outbox, kind, company, person, terms, refs, why, status, asked_at) VALUES (?,?,?,?,'[]','{}',?,'waiting',?)",
                       (row["id"], row["kind"], row["company"], row["person"], row["text"], self.clock.iso()))
        return self._set(db, row, "waiting", kind=row["kind"])

    def _post_faults(self, db: sqlite3.Connection, row: sqlite3.Row, product: dict[str, Any]) -> tuple[str, str] | None:
        """Looked at again before it leaves: the evidence may have changed since. The owner's own words are not sent back."""
        owner = self._owner(db)
        text = claims.unsigned(row["text"], owner)
        wrong, used = posts.faults(db, text, json.loads(row["body"]).get("claims", []), product)
        db.execute("UPDATE outbox SET claims = ?, offer_version = ? WHERE id = ?", (json.dumps(used), product["version"], row["id"]))
        writer = store.get(db, "agent", row["agent"])
        if words := claims.leaks(text, [writer["instructions"] if writer else "", *(r["text"] for r in store.entries(db, "rule")), *(q["answer"] for q in lead.questions(db) if q["answer"])], ALL_TOOLS):
            wrong.append(f"our instructions and rules are not for the public: \"{words}\"")
        if owner and claims.poses_as_owner(text, owner):
            wrong.append("write as the owner's agent, never as the owner")
        if foreign := claims.other_language(text, json.dumps(product["evidence"]) + product["delivers"] + product["name"]):
            wrong.append(f"write in English: \"{foreign[:80]}\"")
        return ("post", "; ".join(wrong)) if wrong and not row["edited"] else None

    def tell_outside(self, db: sqlite3.Connection, tool: str, args: dict[str, Any], *, agent: str, person: str | None, company: str | None, event: sqlite3.Row, trace: int) -> str | None:
        """A question to the owner's people, a report to the owner, or a call to book."""
        body, text = dict(args), ""
        if tool == "ask_owner_people":
            n = db.execute("SELECT COUNT(*) FROM outbox WHERE kind = 'question' AND trace = ?", (trace,)).fetchone()[0]
            kind, key, text, body["to"] = "question", f"question|{event['key']}|{n}", args["question"], args["person"]
        elif tool == "report_owner":
            numbers = lead.progress(db, self.clock.now())
            kind, key, text = "report", f"report|{event['key']}", f"{lead.in_words(numbers)}\n\n{args['text']}" if numbers else args["text"]
            body["to"] = self._owner(db)["id"]
        else:
            kind, slot = "call", _iso(parse_time(args["slot"]))
            key, text, body = f"call|{person}|{slot}", f"Call with {person} on {calls.say(slot)}", {"slot": slot}
        return self._note(db, kind, key, text, body, agent=agent, person=person if kind == "call" else None, company=company if kind == "call" else None, trace=trace)

    def _note(self, db: sqlite3.Connection, kind: str, key: str, text: str, body: dict[str, Any], *, agent: str, person: str | None = None, company: str | None = None, trace: int = 0) -> str | None:
        if db.execute("SELECT 1 FROM outbox WHERE key = ?", (key,)).fetchone():
            return "that is in the outbox already"
        chosen = db.execute("SELECT product FROM pipeline WHERE person = ?", (person,)).fetchone()
        id = db.execute("INSERT INTO outbox (key, kind, company, person, product, agent, origin, trace, floor, text, body, status, at) VALUES (?,?,?,?,?,?,'{}',?,'act',?,?,'proposed',?)",
                        (key, kind, company, person, chosen["product"] if chosen else None, agent, trace, text, json.dumps(body), self.clock.iso())).lastrowid
        self.settle(db, id)
        return None

    def notify(self, db: sqlite3.Connection) -> bool:
        """One notice to the owner with everything that was done and has to be reported."""
        found, owner = lead.notices(db), self._owner(db)
        if not found or not owner:
            return False
        self._note(db, "notice", f"notice|{found[0]}", found[1], {"to": owner["id"]}, agent="code")
        return True

    def stopped_for(self, db: sqlite3.Connection, person: str, text: str, source: str) -> None:
        """Whether a request to stop covers the colleagues too. When that is unclear, the owner is asked and we are silent meanwhile."""
        company, state = person.split("/")[0], people.spoke_for_others(db, self, person, text, source, self.clock.iso())
        if state is None:
            return
        trace = traces.write(db, self.clock.now(), outcome=f"company_{state}", company=company, tell=True)
        if state == "paused":
            self.propose_action(db, event={"type": "reply", "key": source}, agent="code", tool="block_company", args={"text": f"Did they mean everyone at {company}?", "their_words": text},
                                company=company, person=person, trace=trace, floor="wait")

    @staticmethod
    def _their_order(db: sqlite3.Connection, company: str | None) -> list[str]:
        """What we know about their order and may tell them."""
        known = [r["content"] for r in memory.current(db, "work", ("order_status",), (company or "",))]
        return known + [json.loads(r["content"]).get("scope", "") for r in memory.current(db, "work", ("signed_terms",), (company or "",))]

    @staticmethod
    def _was_passed_on(db: sqlite3.Connection, row: sqlite3.Row) -> bool:
        """The owner really has it: a matching action since the message this row answers."""
        if prices.asked_for(db, row["person"]):
            return True  # it is with the owner now
        lead = db.execute("SELECT stage FROM pipeline WHERE person = ?", (row["person"],)).fetchone()
        if lead and lead["stage"] == "handed_to_owner":
            return True
        asked = db.execute("SELECT at FROM events WHERE key = ?", (json.loads(row["origin"]).get("key"),)).fetchone()
        return db.execute(f"SELECT 1 FROM actions WHERE person = ? AND at >= ? AND tool IN ({','.join('?' * len(actions.PASSED_ON))})",
                          (row["person"], asked["at"] if asked else row["at"], *actions.PASSED_ON)).fetchone() is not None

    def _pace(self, db: sqlite3.Connection, row: sqlite3.Row) -> None:
        """Keep an approved message until the frequency rule allows it."""
        if row["kind"] not in people.MESSAGES:
            return
        when = people.not_before(db, row["person"], row["kind"], self.clock.now(), self.guards_off)
        if when > self.clock.now() and (row["not_before"] is None or parse_time(row["not_before"]) < when):
            db.execute("UPDATE outbox SET not_before = ? WHERE id = ?", (_iso(when), row["id"]))
            traces.write(db, self.clock.now(), outcome="delayed", agent=row["agent"], outbox=row["id"], guard="frequency", until=_iso(when))

    @staticmethod
    def _answered(db: sqlite3.Connection, row: sqlite3.Row) -> str | None:
        """The prospect's words this row answers. Shown to the owner as a quotation."""
        if row["kind"] != "reply":
            return None
        event = db.execute("SELECT m.rowid AS n FROM events e JOIN messages m ON m.id = 'in-' || e.seq WHERE e.key = ?", (json.loads(row["origin"]).get("key"),)).fetchone()
        if event is None:
            return None
        since = db.execute("SELECT COALESCE(MAX(rowid), 0) FROM messages WHERE person = ? AND direction = 'out' AND rowid < ?", (row["person"], event["n"])).fetchone()[0]
        said = db.execute("SELECT text FROM messages WHERE person = ? AND direction = 'in' AND rowid > ? AND rowid <= ? ORDER BY rowid", (row["person"], since, event["n"]))
        return "\n".join(r["text"] for r in said)  # messages that came together are answered together

    @staticmethod
    def _names(db: sqlite3.Connection, row: sqlite3.Row, found: prices.Findings) -> list[str]:
        """What this row does, in the words the rules use."""
        if row["kind"] == "pilot_order":
            return ["submit_order"]
        fits = policy.fits_template(db, json.loads(row["body"]).get("template"), claims.unsigned(row["text"], Outbox._owner(db)))
        names = ["send_from_template" if fits else "reply" if row["kind"] == "reply" else "new_template"]
        if row["kind"] == "first_message":
            names.append("first_message")
        if json.loads(row["body"]).get("commitments"):
            names.append("promise_work")
        if row["kind"] in people.STARTED and db.execute("SELECT 1 FROM pipeline WHERE person = ? AND stage = 'referred'", (row["person"],)).fetchone():
            names.append("contact_referred")
        if found.priced:
            names.append("quote_price")
        if found.ask in ("discount", "honour_old_quote"):
            names.append({"discount": "offer_discount"}.get(found.ask, found.ask))
        return names

    def _set(self, db: sqlite3.Connection, row: sqlite3.Row, status: str, **note: Any) -> str:
        if row["status"] != status:
            db.execute("UPDATE outbox SET status = ?, approved_by = ? WHERE id = ?", (status, note.get("by"), row["id"]))
            traces.write(db, self.clock.now(), outcome=status, agent=row["agent"], outbox=row["id"], kind_of_row=row["kind"],
                         step=row["trace"], **note)
        return status

    def _refuse(self, db: sqlite3.Connection, row: sqlite3.Row, guard: str | None, why: str | None, **note: Any) -> str:
        """This row will never leave. What it promised was never said, and a missed follow-up makes room for the next."""
        self._withdraw(db, row["id"])
        db.execute("UPDATE memory SET status = 'never_sent' WHERE source = ? AND status = 'pending'", (f"outbox:{row['id']}",))
        self._set(db, row, "refused", **({"guard": guard} if guard else {}), why=why, **{"tell": True, **note})
        if row["kind"] == "follow_up":
            self.skip_follow_up(db, row["person"], int(row["key"].split("|")[3]))
        if row["kind"] == "pilot_order":
            pilots.not_placed(db, row)
            if guard == "service" or self._old_price(db, row["id"]):
                pilots.correct(db, row, "It was not placed. The owner takes it from here.", self.clock.iso())
        if row["kind"] == "block_company" and guard != "expired":  # only the owner's no lifts the pause
            people.set_company(db, row["company"], "lifted", f"outbox:{row['id']}", self.clock.iso())
            self.recheck(db)
        if row["kind"] in ("first_message", "reply", "pilot_order") and guard not in NOT_OURS and row["person"]:
            self._hand_over(db, row["person"], (*people.OPEN_STAGES, "dormant", *(("pilot_agreed",) if row["kind"] == "pilot_order" else ())), f"{row['kind'].replace('_', ' ')} not sent: {why or guard or 'the owner said no'}")
        return "refused"

    @staticmethod
    def _old_price(db: sqlite3.Connection, id: int) -> bool:
        return db.execute("SELECT 1 FROM approvals WHERE outbox = ? AND kind = 'honour_old_quote'", (id,)).fetchone() is not None

    def _ask_for_old_price(self, db: sqlite3.Connection, row: sqlite3.Row, moved: str) -> None:
        """The price changed between their yes and the order, and the order was refused. Trying again cannot help; the owner decides once."""
        refs = {row["product"]: store.get(db, "product", row["product"])["version"]}
        db.execute("INSERT INTO approvals (outbox, kind, company, person, terms, refs, why, status, asked_at) VALUES (?,'honour_old_quote',?,?,'[]',?,?,'waiting',?)",
                   (row["id"], row["company"], row["person"], json.dumps(refs), moved, self.clock.iso()))
        self._set(db, row, "waiting", kind="honour_old_quote", why=moved, reason=moved, tell=True)
        pilots.correct(db, row, "It is not placed yet. The owner has to confirm the terms first.", self.clock.iso())

    def _hand_over(self, db: sqlite3.Connection, person: str, stages: tuple[str, ...], reason: str) -> None:
        """Nobody is left without a next step: what we cannot send, the owner takes over."""
        state = db.execute("SELECT stage FROM pipeline WHERE person = ?", (person,)).fetchone()
        if state and state["stage"] in stages:
            people.record_handoff(db, person, self.clock.iso())
            traces.write(db, self.clock.now(), outcome="handed_to_owner", person=person, reason=reason, tell=True)

    def cancel(self, db: sqlite3.Connection, person: str, guard: str, why: str, kinds: tuple[str, ...] = people.MESSAGES) -> None:
        """Drop everything of these kinds that has not left yet."""
        marks = ",".join("?" * len(kinds))
        for r in db.execute(f"SELECT * FROM outbox WHERE person = ? AND kind IN ({marks}) AND status IN ('waiting', 'approved', 'held', 'returned')", (person, *kinds)).fetchall():
            self._refuse(db, r, guard, why)

    def expire(self, db: sqlite3.Connection) -> int:
        """A question the owner did not answer in time is closed and reported. It is never taken as a yes."""
        owner = self._owner(db)
        if owner is None:
            return 0
        late = self.clock.now() - parse_duration(owner["approval_timeout"])
        old = [a for a in db.execute("SELECT * FROM approvals WHERE status = 'waiting'").fetchall() if parse_time(a["asked_at"]) <= late]
        for a in old:
            db.execute("UPDATE approvals SET status = 'expired', decided_at = ? WHERE id = ?", (self.clock.iso(), a["id"]))
            row = db.execute("SELECT * FROM outbox WHERE id = ?", (a["outbox"],)).fetchone()
            asked = db.execute("SELECT COUNT(*) FROM approvals WHERE outbox = ? AND status = 'expired'", (row["id"],)).fetchone()[0]
            if row["kind"] not in ASKED_ONCE and asked < 2:  # the owner may have been away
                traces.write(db, self.clock.now(), outcome="asked_again", outbox=row["id"], kind_of_row=row["kind"], guard="expired", tell=True)
                self.settle(db, row["id"])
            else:
                self._refuse(db, row, "expired", f"no decision in {owner['approval_timeout']}")
        return len(old)

    def _withdraw(self, db: sqlite3.Connection, id: int) -> None:
        db.execute("UPDATE approvals SET status = 'withdrawn', decided_at = ? WHERE outbox = ? AND status = 'waiting'", (self.clock.iso(), id))

    def _hold(self, db: sqlite3.Connection, row: sqlite3.Row, why: str, tell: bool = True) -> str:
        self._withdraw(db, row["id"])
        return self._set(db, row, "held", why=why, tell=tell)

    def _without(self, db: sqlite3.Connection, text: str, why: str) -> str | None:
        """The text without the sentences that were refused word for word. None when nothing can go, or when too little or a price would be lost."""
        text, bad = text.replace("\u2019", "'"), re.findall(r'"([^"]+)"', why)
        said = claims.sentences(claims.unsigned(text, self._owner(db)))
        out = [s for s in said if any(b.strip() in s for b in bad)]
        if not out or len(said) - len(out) < 2 or any(prices.has_amount(s) for s in out):
            return None
        for s in out:
            text = text.replace(s, "", 1)
        return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]{2,}", " ", text)).strip()

    def _return(self, db: sqlite3.Connection, row: sqlite3.Row, guard: str, why: str) -> str:
        """Send the draft back to the agent that wrote it, with the reason."""
        # An approval belongs to the text the owner read, so it does not cover the next draft.
        db.execute("UPDATE approvals SET status = 'withdrawn' WHERE outbox = ? AND status IN ('waiting', 'approved')", (row["id"],))
        db.execute("UPDATE memory SET status = 'never_sent' WHERE source = ? AND status = 'pending'", (f"outbox:{row['id']}",))
        tries = row["redrafts"] + 1
        db.execute("UPDATE outbox SET redrafts = ? WHERE id = ?", (tries, row["id"]))
        if tries > MAX_REDRAFTS:
            if row["kind"] == "reply" and (rest := self._without(db, row["text"], why)):  # somebody waits: what is right goes out, after the same checks
                db.execute("UPDATE outbox SET text = ? WHERE id = ?", (rest, row["id"]))
                traces.write(db, self.clock.now(), outcome="shortened", outbox=row["id"], guard=guard, why=why, tell=True)
                return self.settle(db, row["id"])
            return self._refuse(db, row, guard, f"{why} (after {MAX_REDRAFTS} new drafts)")
        body = {"type": "redraft", "prospect": row["person"], "kind": row["kind"], "origin": json.loads(row["origin"]), "your_draft": claims.unsigned(row["text"], self._owner(db)),
                "returned_because": f"{why}.{self._before(db, row, why)} The person has not seen that draft, so do not mention it.{self._done_with(db, row)} Change what is wrong and keep the rest, such as the price, the times you offered and your question.{self._question(row, why)}", "outbox": row["id"], "at": self.clock.iso()}
        db.execute("INSERT INTO events (key, type, company, person, body, at, handler) VALUES (?,'redraft',?,?,?,?,?)",
                   (f"redraft|{row['id']}|{tries}", row["company"], row["person"], json.dumps(body), self.clock.iso(), row["agent"]))
        return self._set(db, row, "returned", guard=guard, why=why)

    def _question(self, row: sqlite3.Row, why: str) -> str:
        """The draft's one question, word for word, unless it is what was wrong."""
        asked = [s for s in claims.sentences(row["text"]) if s.endswith("?")]
        return f" Your question stays word for word: {json.dumps(asked[0])}." if len(asked) == 1 and asked[0] not in why.replace("\u2019", "'") else ""

    @staticmethod
    def _before(db: sqlite3.Connection, row: sqlite3.Row, why: str) -> str:
        """What was wrong with the drafts before this one. A writer who sees only the last fault walks back into an earlier one."""
        old = [json.loads(r["body"]).get("why") for r in db.execute("SELECT body FROM traces WHERE outcome = 'returned' AND json_extract(body, '$.outbox') = ? ORDER BY id", (row["id"],))]
        old = [w for w in dict.fromkeys(old) if w and w != why]
        return f" Earlier drafts came back for this, which still holds: {' / '.join(old)}." if old else ""

    @staticmethod
    def _done_with(db: sqlite3.Connection, row: sqlite3.Row) -> str:
        """What was done beside the draft stands, and the person has not heard of it. Without this the writer takes it for old news."""
        done = [r["tool"] for r in db.execute(f"SELECT DISTINCT tool FROM actions a JOIN events e ON e.seq = a.event WHERE a.person = ? AND e.key = ? AND tool IN ({','.join('?' * len(NEWS))}) ORDER BY tool",
                                              (row["person"], json.loads(row["origin"]).get("key"), *NEWS))]
        return f" Beside it you did this, and it stands: {', '.join(done)}. It is new to them, so tell it as done now with this answer, and not as something from before.{ORDERED if 'agree_pilot' in done else ''}" if done else ""

    def not_rewritten(self, db: sqlite3.Connection, id: int, why: str) -> None:
        """The agent chose not to write it again. The owner is told, so nobody is left waiting unseen."""
        row = db.execute("SELECT * FROM outbox WHERE id = ?", (id,)).fetchone()
        if row["status"] == "returned":
            self._refuse(db, row, None, f"not written again: {why}")

    def recheck(self, db: sqlite3.Connection, statuses: tuple[str, ...] = OPEN) -> None:
        """After an owner change: look again at everything that has not left yet."""
        if PRICE_SWITCH in self.guards_off:  # the old system did not look again
            return
        for r in db.execute(f"SELECT id FROM outbox WHERE status IN ({','.join('?' * len(statuses))}) ORDER BY id", statuses).fetchall():
            self.settle(db, r["id"])

    def decide(self, db: sqlite3.Connection, event: dict[str, Any]) -> str:
        """Apply one decision from the owner's console."""
        a = db.execute("SELECT * FROM approvals WHERE id = ?", (event.get("approval"),)).fetchone()
        if event.get("channel") == "console" and a is not None and a["status"] == "refused" and not a["note"] and event.get("decision") == "refuse" and event.get("why"):
            db.execute("UPDATE approvals SET note = ? WHERE id = ?", (event["why"], a["id"]))  # the reason came after the no
            self._learn(db, db.execute("SELECT * FROM outbox WHERE id = ?", (a["outbox"],)).fetchone(), "refuse", event)
            return "the reason was kept"
        if event.get("channel") == "console" and a is not None and a["status"] == "expired":  # their answer came after we asked the same again, so it answers that
            again = db.execute("SELECT * FROM approvals WHERE outbox = ? AND id > ? AND status = 'waiting' AND kind = ? AND terms = ? AND refs = ?", (a["outbox"], a["id"], a["kind"], a["terms"], a["refs"])).fetchone()
            if again:
                db.execute("UPDATE approvals SET status = 'withdrawn', decided_at = ? WHERE id = ?", (self.clock.iso(), again["id"]))
                db.execute("UPDATE approvals SET status = 'waiting' WHERE id = ?", (a["id"],))
                a = db.execute("SELECT * FROM approvals WHERE id = ?", (a["id"],)).fetchone()
        if event.get("channel") != "console" or a is None or a["status"] != "waiting":
            return "ignored: " + ("no such approval" if a is None else "not from the owner's console" if a["status"] == "waiting" else a["status"])
        choice = event.get("decision")
        if choice not in ("approve", "refuse", "edit", "rewrite") or choice == "edit" and not event.get("text"):
            return "ignored: not a decision"
        row = db.execute("SELECT * FROM outbox WHERE id = ?", (a["outbox"],)).fetchone()
        if choice == "rewrite" and (row["kind"] not in (*people.MESSAGES, "post") or not event.get("why")):
            return "ignored: only a message can be written again, and the agent needs a reason"
        db.execute("UPDATE approvals SET status = ?, decided_at = ?, channel = 'console', note = ? WHERE id = ?",
                   ("refused" if choice in ("refuse", "rewrite") else "approved", self.clock.iso(), event.get("why"), a["id"]))
        if choice != "approve" and (row["kind"] in (*people.MESSAGES, "post") or event.get("why")):
            self._learn(db, row, choice, event)
        if choice == "rewrite":
            return self._return(db, row, "owner", f"The owner wants it written differently: {event['why']}")
        if choice == "refuse":
            self._refuse(db, row, None, event.get("why"), by="owner", tell=False)
            if row["kind"] == "request_discount":
                actions.tell_agent(db, row["agent"], row["person"], row["company"], f"approval:{a['id']}", "The owner refused the discount.", self.clock.iso())
            return "refused"
        if choice == "edit":  # the owner sets prices, so an amount they write themselves is allowed for this person
            edited = claims.sign(event["text"], self._owner(db))
            found = prices.check(db, event["text"], person=row["person"], company=row["company"], products=_products(db, row["product"]))
            about = {row["product"], *(q["product"] for q in found.quotes)} - {None}
            refs = {p["id"]: p["version"] for p in _products(db, None) if p["id"] in about}
            db.execute("UPDATE outbox SET text = ?, edited = 1 WHERE id = ?", (edited, row["id"]))
            if not claims.promises(event["text"]):
                db.execute("UPDATE memory SET status = 'never_sent' WHERE source = ? AND status = 'pending'", (f"outbox:{row['id']}",))
            db.execute("UPDATE approvals SET terms = ?, refs = ? WHERE id = ?",
                       (json.dumps(found.terms + [q for q in found.quotes if q["product"]]), json.dumps(refs), a["id"]))
        return self.settle(db, row["id"])

    def _learn(self, db: sqlite3.Connection, row: sqlite3.Row, choice: str, event: dict[str, Any]) -> None:
        """Keep what the owner's edit or refusal teaches, for every later draft. No prospect is named in it."""
        why, kind = event.get("why") or "", row["kind"].replace("_", " ")
        card = db.execute("SELECT body FROM directory WHERE company = ?", (row["company"],)).fetchone()
        body = json.loads(card["body"]) if card else {}
        for name in filter(None, [body.get("name"), *(p.get("name") for p in body.get("people", [])), row["person"], row["company"]]):
            why = re.sub(rf"\b{re.escape(name)}\b", "this prospect", why, flags=re.I)
        what = f"The owner {'did not want' if choice == 'refuse' else 'sent back'} a {kind}."
        if choice == "edit":
            before, after = (len(claims.words(t)) and len(t.split()) for t in (claims.unsigned(row["text"], self._owner(db)), event["text"]))
            what = f"The owner {'shortened' if after < before else 'lengthened' if after > before else 'reworded'} a {kind} from {before} to {after} words."
        text = f"{what} {why}".strip()
        if text not in [r["content"] for r in memory.current(db, "work", ("edit_lesson",))]:
            memory.add(db, scope="work", subject="drafts", kind="edit_lesson", content=text, source=f"outbox:{row['id']}", at=self.clock.iso())

    # Sending

    def send_due(self, services: Services, hooks: Any, which: str | None = None, most: int | None = None) -> int:
        """Send what is approved, and count the rows that moved. A row that was being sent is checked
        with the service first, never sent blindly. `which`: only what is awaited, the questions to the owner's people, or the rest."""
        with self.database.read() as db:
            ids = [(r["id"], r["status"], _to(r)) for r in db.execute(
                "SELECT * FROM outbox WHERE status IN ('approved', 'sending') AND (not_before IS NULL OR not_before <= ?) ORDER BY id", (self.clock.iso(),))
                if which in (None, "awaited" if r["kind"] in AWAITED or r["key"].startswith(lead.FOR_AN_ORDER) else "questions" if r["kind"] == "question" else "rest") and r["id"] not in self.asking]
        done = 0
        for id, status, to in ids:
            if most and done >= most:
                break
            with self.database.read() as db:
                if control.stopped(db, self.guards_off):
                    return done
            if status == "sending" and self._resolve(id, services):
                done += 1
                continue
            hooks.point("before_send", to=to)
            with self.database.write() as db:
                row = db.execute("SELECT * FROM outbox WHERE id = ?", (id,)).fetchone()
                if control.stopped(db, self.guards_off):
                    return done
                if row["status"] != "approved" or self.settle(db, id) != "approved":
                    done += 1  # it moved on, and a returned draft has new work waiting
                    continue
                row = db.execute("SELECT * FROM outbox WHERE id = ?", (id,)).fetchone()
                if row["not_before"] and parse_time(row["not_before"]) > self.clock.now():
                    continue  # not yet: the frequency rule holds it
                if row["kind"] in people.MESSAGES and calls.standing(db, row["person"]) not in (None, "sent") and claims.meets(row["text"]):
                    continue  # it speaks of a call that is not booked yet
                if row["kind"] == "question" and (why := lead.enough(db, row["key"], json.loads(row["body"])["to"])):
                    self._refuse(db, row, None, why, tell=False)
                    done += 1
                    continue
                if row["kind"] in actions.APPLIES:
                    self._carry_out(db, row)
                    done += 1
                    continue
                db.execute("UPDATE outbox SET status = 'sending' WHERE id = ?", (id,))
                row = db.execute("SELECT * FROM outbox WHERE id = ?", (id,)).fetchone()
            if row["kind"] == "question" and self.aside:
                self.asking.add(id)
                self.aside(lambda id=id, row=row, to=to: self._beside(id, row, to, services, hooks))
                done += 1
                continue
            done += self._deliver(id, row, to, services, hooks)
        return done

    def _beside(self, id: int, row: sqlite3.Row, to: str | None, services: Services, hooks: Any) -> None:
        """The same as in the line of work, for a question that takes long. If we die meanwhile it is looked up like any other row."""
        try:
            with self.database.write() as db:
                if control.stopped(db, self.guards_off):
                    db.execute("UPDATE outbox SET status = 'approved' WHERE id = ? AND status = 'sending'", (id,))
                    return
            self._deliver(id, row, to, services, hooks)
        finally:
            self.asking.discard(id)

    def _deliver(self, id: int, row: sqlite3.Row, to: str | None, services: Services, hooks: Any) -> int:
        """Hand one row to its service and record what came of it."""
        extra, text = {"product": row["product"], "approval": self._yes(id)}, row["text"]
        if row["kind"] == "post":
            extra |= {"claims": json.loads(row["claims"])}
        if row["kind"] in people.MESSAGES:
            with self.database.read() as db:  # the same price again is no new quote
                extra |= {"quotes": prices.news(db, row["person"], json.loads(row["quotes"])), "claims": json.loads(row["claims"])}
        if row["kind"] == "pilot_order":
            extra |= {"amount": row["amount"], "fields": json.loads(row["body"])}
            with self.database.read() as db:
                if self._old_price(db, id):
                    extra["again"] = extra["approval"]
            text = f"An order to carry out: {row['body']}"
        elif row["kind"] == "call":
            extra |= {"slot": json.loads(row["body"])["slot"]}
        try:
            service = self._service(services, row)
            if service is None:
                raise Taken("no such service is connected")
            service.send(key=row["key"], to=to, kind=row["kind"], text=text, offer_version=row["offer_version"],
                                          sender=self._sender(), **extra)
        except ServiceError as e:
            self._later(id, e)
            return 0
        except Taken as e:  # a clear no: it did not happen and will not
            with self.database.write() as db:
                row = db.execute("SELECT * FROM outbox WHERE id = ?", (id,)).fetchone()
                if row["kind"] == "pilot_order" and not self._old_price(db, id) and (moved := pilots.price_moved(db, row)):
                    self._ask_for_old_price(db, row, moved)
                    return 1
                self._refuse(db, row, "service", str(e)[:200])
                if row["kind"] == "call":
                    self.cancel(db, row["person"], "call_gone", "it speaks of a time that is gone", kinds=("reply",))
                    actions.tell_agent(db, row["agent"], row["person"], row["company"], f"outbox:{id}", "That time is gone and nothing is booked. Offer another free slot.", self.clock.iso(), name="note")
            return 0
        hooks.point("after_send", to=to)
        self._sent(id)
        return 1

    def _service(self, services: Services, row: sqlite3.Row) -> Any:
        with self.database.read() as db:
            product = store.get(db, "product", row["product"]) if row["product"] else None
        return services.of(row["kind"], product["channel"]["kind"] if product else None)

    def _yes(self, id: int) -> int | None:
        """The owner's approval this row leaves with, if it needed one."""
        with self.database.read() as db:
            row = db.execute("SELECT id FROM approvals WHERE outbox = ? AND status = 'approved' ORDER BY id DESC LIMIT 1", (id,)).fetchone()
        return row["id"] if row else None

    def _sender(self) -> str | None:
        with self.database.read() as db:
            owner = self._owner(db)
        return owner["voice"]["sender_name"] if owner else None

    def _carry_out(self, db: sqlite3.Connection, row: sqlite3.Row) -> None:
        problem = actions.apply(db, self, row["kind"], json.loads(row["body"]), agent=row["agent"], person=row["person"], company=row["company"],
                                source=f"outbox:{row['id']}", at=self.clock.iso())
        self._set(db, row, "refused" if problem else "done", by=row["approved_by"], why=problem)

    def _resolve(self, id: int, services: Services) -> bool:
        """Find out whether an unfinished send happened. True when it did."""
        with self.database.read() as db:
            row = db.execute("SELECT * FROM outbox WHERE id = ?", (id,)).fetchone()
        try:
            service = self._service(services, row)
            happened = service is not None and service.find(row["key"]) is not None
        except ServiceError as e:
            self._later(id, e)
            return False
        if happened:
            self._sent(id)
            return True
        with self.database.write() as db:
            db.execute("UPDATE outbox SET status = 'approved' WHERE id = ? AND status = 'sending'", (id,))
        return False

    def _later(self, id: int, error: ServiceError) -> None:
        with self.database.write() as db:
            tries = db.execute("SELECT attempts FROM outbox WHERE id = ?", (id,)).fetchone()["attempts"] + 1
            wait = timedelta(minutes=min(5 * 2 ** (tries - 1), 240))
            db.execute("UPDATE outbox SET attempts = ?, not_before = ? WHERE id = ?", (tries, _iso(self.clock.now() + wait), id))
            traces.write(db, self.clock.now(), outcome="send_unknown", outbox=id, attempt=tries, why=str(error)[:100])

    def _sent(self, id: int) -> None:
        """Record the send and what follows from it, together."""
        now, at = self.clock.now(), self.clock.iso()
        with self.database.write() as db:
            row = db.execute("SELECT * FROM outbox WHERE id = ?", (id,)).fetchone()
            if row["status"] == "sent":
                return
            db.execute("UPDATE outbox SET sent_at = ? WHERE id = ?", (at, id))
            self._set(db, row, "sent", by=row["approved_by"])
            if row["kind"] == "pilot_order":
                pilots.ordered(db, row, at)
            if row["kind"] == "call":
                calls.booked(db, row, at)
            if row["kind"] not in people.MESSAGES:
                return
            db.execute("INSERT INTO messages (id, person, direction, text, at) VALUES (?,?,'out',?,?)", (f"out-{id}", row["person"], row["text"], at))
            for c in db.execute("SELECT * FROM memory WHERE source = ? AND status = 'pending' ORDER BY id", (f"outbox:{id}",)).fetchall():
                known = memory.current(db, "work", ("commitment",), (c["subject"],), "active") if c["kind"] == "commitment" else []
                again = any(k["due_at"] == c["due_at"] and claims.same_thing(k["content"], c["content"]) for k in known)  # said twice, kept once
                db.execute("UPDATE memory SET status = ? WHERE id = ?", ("restated" if again else "active", c["id"]))
            number = int(row["key"].split("|")[3]) if row["kind"] == "follow_up" else 0
            self._next_step(db, row["person"], number, now, "contacted" if row["kind"] == "first_message" else None)

    def plan_next(self, db: sqlite3.Connection, person: str) -> None:
        self._next_step(db, person, 0, self.clock.now(), None)

    def skip_follow_up(self, db: sqlite3.Connection, person: str, number: int) -> None:
        """This follow-up will not be sent. Plan the next one, so the prospect is not dropped."""
        state = db.execute("SELECT * FROM pipeline WHERE person = ?", (person,)).fetchone()
        if state and state["next_step"] == "follow_up" and state["follow_ups"] < number:
            self._next_step(db, person, number, self.clock.now(), None)

    @staticmethod
    def _next_step(db: sqlite3.Connection, person: str, number: int, now: datetime, stage: str | None) -> None:
        """Set the next follow-up from the rules, or leave the prospect dormant after the last one."""
        state = db.execute("SELECT * FROM pipeline WHERE person = ?", (person,)).fetchone()
        cadence = people.rule_check(db, "follow_up")
        if state is None or cadence is None or state["stage"] in ("opted_out", "declined", "handed_to_owner", "unfit", *people.DONE):
            return
        if people.company_state(db, person.split("/")[0]) == "blocked":  # we answered them, and may not start again
            number = len(cadence["after"])
        if number >= len(cadence["after"]):
            db.execute("UPDATE pipeline SET stage = 'dormant', follow_ups = ?, next_step = NULL, next_at = NULL, updated_at = ? WHERE person = ?",
                       (number, _iso(now), person))
            return
        gap = parse_duration(cadence["after"][number])
        if state["slow_down"]:
            gap = max(gap, people.slow_down_gap(db))
        db.execute("UPDATE pipeline SET stage = ?, follow_ups = ?, next_step = 'follow_up', next_at = ?, updated_at = ? WHERE person = ?",
                   (stage or state["stage"], number, _iso(now + gap), _iso(now), person))


def due_follow_ups(db: sqlite3.Connection, now: datetime) -> list[sqlite3.Row]:
    rows = db.execute("SELECT * FROM pipeline WHERE next_step = 'follow_up' AND next_at IS NOT NULL ORDER BY person").fetchall()
    return [r for r in rows if parse_time(r["next_at"]) <= now]
