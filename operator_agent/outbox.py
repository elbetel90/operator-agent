"""Every side effect is one row here, and leaves once.

`settle` is the only place that decides what happens to a row: send, wait for the owner, go back
for another draft, hold, or refuse. It runs when a row is proposed, when the owner changes
something, when the owner decides, and again in the moment before sending.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from typing import Any

from . import memory, policy, prices, traces
from .clock import VirtualClock, parse_duration, parse_time
from .db import Database
from .registry import store
from .services import ServiceError, Services

MAX_REDRAFTS = 3
OPEN = ("waiting", "approved", "held")
MESSAGES = {"draft_message", "draft_reply", "draft_update"}
TOOLS = MESSAGES | {"submit_order"}
PRICE_SWITCH, KEY_SWITCH, TERMS_SWITCH = "send_time_price_recheck", "outbox_dedupe_and_sweep_lease", "order_uses_agreed_terms"


def _iso(t: datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


def _products(db: sqlite3.Connection, first: str | None) -> list[dict[str, Any]]:
    live = [p for p in store.entries(db, "product") if p["status"] == "live"]
    return sorted(live, key=lambda p: p["id"] != first)


def _sequence(db: sqlite3.Connection, person: str) -> int:
    """A new run of follow-ups starts each time the person writes."""
    return db.execute("SELECT COUNT(*) FROM messages WHERE person = ? AND direction = 'in'", (person,)).fetchone()[0]


def follow_up_key(db: sqlite3.Connection, person: str, number: int) -> str:
    return f"follow_up|{person}|{_sequence(db, person)}|{number}"


class Outbox:
    def __init__(self, database: Database, clock: VirtualClock, guards_off: frozenset[str] = frozenset()):
        self.database, self.clock, self.guards_off = database, clock, guards_off  # guards_off: the eval runner only

    # Proposing

    def propose(self, db: sqlite3.Connection, *, event: dict[str, Any], agent: str, tool: str, args: dict[str, Any],
                company: str | None, person: str | None, trace: int, floor: str) -> tuple[int | None, str | None]:
        """Put one action in the outbox. Returns the row, or why nothing was added."""
        origin = event.get("origin") or {"type": event["type"], "key": event.get("key"), "number": event.get("number")}
        if tool == "submit_order":
            built, problem = self._order(db, args, company)
        else:
            built, problem = self._message(db, origin, tool, args, person)
        if problem:
            return None, problem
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
        self.settle(db, id)
        return id, None

    def _message(self, db: sqlite3.Connection, origin: dict[str, Any], tool: str, args: dict[str, Any],
                 person: str | None) -> tuple[dict[str, Any], str | None]:
        if not person:
            return {}, "no person to write to"
        if tool == "draft_reply":
            kind, key = "reply", f"reply|{person}|{origin['key']}"
        elif tool == "draft_update":
            kind, key = "update", f"update|{person}|{origin['key']}"
        elif origin["type"] == "follow_up_due":
            state = db.execute("SELECT follow_ups FROM pipeline WHERE person = ?", (person,)).fetchone()
            number = origin.get("number") or (state["follow_ups"] if state else 0) + 1
            kind, key = "follow_up", follow_up_key(db, person, number)
        else:
            kind, key = "first_message", f"first_message|{person}"
        return {"kind": kind, "key": key, "text": args["text"], "body": json.dumps(args)}, None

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
        fields.update({k: pilot for k, holds in names.items() if holds == "pilot.id"})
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
        found = prices.Findings()
        products = _products(db, row["product"])
        if row["kind"] != "pilot_order" and PRICE_SWITCH not in self.guards_off:
            found = prices.check(db, row["text"], person=row["person"], company=row["company"], products=products)
        about = {row["product"], *(q["product"] for q in found.quotes)} - {None}
        refs = {p["id"]: p["version"] for p in products if p["id"] in about}
        db.execute("UPDATE outbox SET quotes = ?, offer_version = ? WHERE id = ?",
                   (json.dumps(found.quotes), product["version"] if product else None, id))
        if product and product["status"] != "live":
            return self._hold(db, row, f"{product['id']} is {product['status']}")
        if found.wrong:
            return self._return(db, row, "price", "; ".join(found.wrong))

        names = self._names(db, row, found)
        level = policy.tier(db, names, row["floor"])
        if level == "never":
            self._withdraw(db, id)
            return self._set(db, row, "refused", guard="policy", why=f"never allowed: {names}")
        last = db.execute("SELECT * FROM approvals WHERE outbox = ? ORDER BY id DESC LIMIT 1", (id,)).fetchone()
        same_offer = last is not None and (not found.ask or json.loads(last["refs"]) == refs)
        if last is not None and last["status"] == "approved" and same_offer:
            return self._set(db, row, "approved", by="owner")
        if level != "wait" and not found.ask:
            self._withdraw(db, id)
            return self._set(db, row, "approved", by="policy", tell=level == "act_and_tell")
        kind = found.ask or ("price" if found.quotes else row["kind"])
        if last is not None and last["status"] == "waiting" and same_offer and last["kind"] == kind:
            return self._set(db, row, "waiting")
        self._withdraw(db, id)
        db.execute("INSERT INTO approvals (outbox, kind, company, person, terms, refs, why, status, asked_at) VALUES (?,?,?,?,?,?,?,'waiting',?)",
                   (id, kind, row["company"], row["person"], json.dumps(found.terms), json.dumps(refs), found.why, self.clock.iso()))
        return self._set(db, row, "waiting", kind=kind, why=found.why)

    @staticmethod
    def _names(db: sqlite3.Connection, row: sqlite3.Row, found: prices.Findings) -> list[str]:
        """What this row does, in the words the rules use."""
        if row["kind"] == "pilot_order":
            return ["submit_order"]
        fits = policy.fits_template(db, json.loads(row["body"]).get("template"), row["text"])
        names = ["send_from_template" if fits else "reply" if row["kind"] == "reply" else "new_template"]
        if row["kind"] == "first_message":
            names.append("first_message")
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

    def _withdraw(self, db: sqlite3.Connection, id: int) -> None:
        db.execute("UPDATE approvals SET status = 'withdrawn', decided_at = ? WHERE outbox = ? AND status = 'waiting'", (self.clock.iso(), id))

    def _hold(self, db: sqlite3.Connection, row: sqlite3.Row, why: str) -> str:
        self._withdraw(db, row["id"])
        return self._set(db, row, "held", why=why, tell=True)

    def _return(self, db: sqlite3.Connection, row: sqlite3.Row, guard: str, why: str) -> str:
        """Send the draft back to the agent that wrote it, with the reason."""
        # An approval belongs to the text the owner read, so it does not cover the next draft.
        db.execute("UPDATE approvals SET status = 'withdrawn' WHERE outbox = ? AND status IN ('waiting', 'approved')", (row["id"],))
        tries = row["redrafts"] + 1
        db.execute("UPDATE outbox SET redrafts = ? WHERE id = ?", (tries, row["id"]))
        if tries > MAX_REDRAFTS:
            return self._set(db, row, "refused", guard=guard, why=f"{why} (after {MAX_REDRAFTS} new drafts)", tell=True)
        body = {"type": "redraft", "prospect": row["person"], "origin": json.loads(row["origin"]), "returned_because": why, "outbox": row["id"], "at": self.clock.iso()}
        db.execute("INSERT INTO events (key, type, company, person, body, at, handler) VALUES (?,'redraft',?,?,?,?,?)",
                   (f"redraft|{row['id']}|{tries}", row["company"], row["person"], json.dumps(body), self.clock.iso(), row["agent"]))
        return self._set(db, row, "returned", guard=guard, why=why)

    def not_rewritten(self, db: sqlite3.Connection, id: int, why: str) -> None:
        """The agent chose not to write it again. The owner is told, so nobody is left waiting unseen."""
        row = db.execute("SELECT * FROM outbox WHERE id = ?", (id,)).fetchone()
        if row["status"] == "returned":
            self._set(db, row, "refused", why=f"not written again: {why}", tell=True)

    def recheck(self, db: sqlite3.Connection) -> None:
        """After an owner change: look again at everything that has not left yet."""
        if PRICE_SWITCH in self.guards_off:
            return
        for r in db.execute(f"SELECT id FROM outbox WHERE status IN ({','.join('?' * len(OPEN))}) ORDER BY id", OPEN).fetchall():
            self.settle(db, r["id"])

    def decide(self, db: sqlite3.Connection, event: dict[str, Any]) -> str:
        """Apply one decision from the owner's console."""
        a = db.execute("SELECT * FROM approvals WHERE id = ?", (event.get("approval"),)).fetchone()
        if event.get("channel") != "console" or a is None or a["status"] != "waiting":
            return "ignored: " + ("no such approval" if a is None else "not from the owner's console" if a["status"] == "waiting" else a["status"])
        choice = event.get("decision")
        if choice not in ("approve", "refuse", "edit") or choice == "edit" and not event.get("text"):
            return "ignored: not a decision"
        db.execute("UPDATE approvals SET status = ?, decided_at = ?, channel = 'console', note = ? WHERE id = ?",
                   ("refused" if choice == "refuse" else "approved", self.clock.iso(), event.get("why"), a["id"]))
        row = db.execute("SELECT * FROM outbox WHERE id = ?", (a["outbox"],)).fetchone()
        if choice == "refuse":
            self._set(db, row, "refused", by="owner", why=event.get("why"))
            return "refused"
        if choice == "edit":  # the owner sets prices, so an amount they write themselves is allowed for this person
            found = prices.check(db, event["text"], person=row["person"], company=row["company"], products=_products(db, row["product"]))
            about = {row["product"], *(q["product"] for q in found.quotes)} - {None}
            refs = {p["id"]: p["version"] for p in _products(db, None) if p["id"] in about}
            db.execute("UPDATE outbox SET text = ? WHERE id = ?", (event["text"], row["id"]))
            db.execute("UPDATE approvals SET terms = ?, refs = ? WHERE id = ?",
                       (json.dumps(found.terms + [q for q in found.quotes if q["product"]]), json.dumps(refs), a["id"]))
        return self.settle(db, row["id"])

    # Sending

    def send_due(self, services: Services, hooks: Any) -> int:
        """Send what is approved, and count the rows that moved. A row that was being sent is checked
        with the service first, never sent blindly."""
        with self.database.read() as db:
            ids = [(r["id"], r["status"], r["person"] or r["company"]) for r in db.execute(
                "SELECT * FROM outbox WHERE status IN ('approved', 'sending') AND (not_before IS NULL OR not_before <= ?) ORDER BY id", (self.clock.iso(),))]
        done = 0
        for id, status, to in ids:
            if status == "sending" and self._resolve(id, services):
                done += 1
                continue
            hooks.point("before_send", to=to)
            with self.database.write() as db:
                row = db.execute("SELECT * FROM outbox WHERE id = ?", (id,)).fetchone()
                if row["status"] != "approved" or self.settle(db, id) != "approved":
                    done += 1  # it moved on, and a returned draft has new work waiting
                    continue
                db.execute("UPDATE outbox SET status = 'sending' WHERE id = ?", (id,))
                row = db.execute("SELECT * FROM outbox WHERE id = ?", (id,)).fetchone()
            extra = {"amount": row["amount"], "fields": json.loads(row["body"])} if row["kind"] == "pilot_order" else {}
            try:
                services.of(row["kind"]).send(key=row["key"], to=to, kind=row["kind"], text=row["text"], offer_version=row["offer_version"], **extra)
            except ServiceError as e:
                self._later(id, e)
                continue
            hooks.point("after_send", to=to)
            self._sent(id)
            done += 1
        return done

    def _resolve(self, id: int, services: Services) -> bool:
        """Find out whether an unfinished send happened. True when it did."""
        with self.database.read() as db:
            row = db.execute("SELECT * FROM outbox WHERE id = ?", (id,)).fetchone()
        try:
            happened = services.of(row["kind"]).find(row["key"]) is not None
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
                return
            db.execute("INSERT INTO messages (id, person, direction, text, at) VALUES (?,?,'out',?,?)", (f"out-{id}", row["person"], row["text"], at))
            self._next_step(db, row, now)

    @staticmethod
    def _next_step(db: sqlite3.Connection, row: sqlite3.Row, now: datetime) -> None:
        """Set the next follow-up from the rules, or leave the prospect dormant after the last one."""
        state = db.execute("SELECT * FROM pipeline WHERE person = ?", (row["person"],)).fetchone()
        checks = {r["check"]["kind"]: r["check"] for r in store.entries(db, "rule")}
        if state is None or "follow_up" not in checks:
            return
        number = int(row["key"].split("|")[3]) if row["kind"] == "follow_up" else 0
        gaps = checks["follow_up"]["after"]
        stage = "contacted" if row["kind"] == "first_message" else state["stage"]
        if number >= len(gaps):
            db.execute("UPDATE pipeline SET stage = 'dormant', follow_ups = ?, next_step = NULL, next_at = NULL, updated_at = ? WHERE person = ?",
                       (number, _iso(now), row["person"]))
            return
        gap = parse_duration(gaps[number])
        if state["slow_down"] and "frequency" in checks:
            gap = max(gap, parse_duration(checks["frequency"]["slow_down_per"]))
        db.execute("UPDATE pipeline SET stage = ?, follow_ups = ?, next_step = 'follow_up', next_at = ?, updated_at = ? WHERE person = ?",
                   (stage, number, _iso(now + gap), _iso(now), row["person"]))


def due_follow_ups(db: sqlite3.Connection, now: datetime) -> list[sqlite3.Row]:
    rows = db.execute("SELECT * FROM pipeline WHERE next_step = 'follow_up' AND next_at IS NOT NULL ORDER BY person").fetchall()
    return [r for r in rows if parse_time(r["next_at"]) <= now]
