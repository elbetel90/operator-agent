"""Our services port on top of a world's tools. The map says which tool; nothing here knows a world by name.

What a service answers is outside text. Only the fields the map names are taken over, and none of them gives orders.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import time
from datetime import datetime
from typing import Any, Callable

from .. import control, memory, people, shown, traces
from ..clock import parse_time
from ..db import Database
from ..mcp import McpClient, McpError
from ..redact import scrub
from ..services import ServiceError, Services, Taken
from . import mapping
from .mapping import LOCAL, at, cut, fill, part, pick, read, translate

logger = logging.getLogger("operator_agent.world")
UNSURE = {408, 425, 429}  # below 500, and still no clear no
MAX_PAGES = 50


class World:
    """Calls tools, and sorts what comes back into an answer, a clear no, or "nobody knows"."""

    def __init__(self, client: McpClient, alive: Callable[[str], None] = lambda _: None, answers: dict[str, Any] | None = None):
        self.client, self.alive, self.answers = client, alive, answers or {}  # answers: how this world says that something went wrong

    def call(self, op: dict[str, Any], values: dict[str, Any]) -> Any:
        self.alive(op["tool"])
        try:
            body, wrong = self.client.ask(op["tool"], cut(op, fill(op.get("args") or {}, translate(op, values))))
        except McpError as e:
            raise ServiceError(f"{op['tool']}: {e}") from None
        error = body.get("error") if isinstance(body, dict) else None
        state = pick(body, self.answers.get("state"))
        if not error and state is not None and state not in self.answers.get("fine", [state]):
            error = state
        if wrong or error:
            code = pick(body, self.answers.get("code")) or (error.get("code") if isinstance(error, dict) else error if isinstance(error, str) else None)
            status = body.get("status") if isinstance(body, dict) else None
            said = f"{op['tool']}: {scrub(str(code or 'error'))[:60]}"
            logger.warning("%s: %s", said, scrub(json.dumps(body if error == state else error or body))[:400])
            if code in (*op.get("refused", ()), *self.answers.get("refused", ())) or isinstance(status, int) and 400 <= status < 500 and status not in UNSURE:
                raise Taken(said)
            failed = ServiceError(said)
            failed.answered = True
            raise failed
        if any(pick(body, path) == value for path, value in op.get("refused_when", {}).items()):
            raise Taken(f"{op['tool']}: refused")
        return body


class Door:
    """What the services share: the world, the map in force and our database."""

    def __init__(self, world: World, database: Database, m: dict[str, Any], begun: datetime | None = None):
        self.world, self.database, self.map, self.begun = world, database, m, begun
        self._found: dict[str, Any] | None = None
        self.aside: Callable[[Callable[[], Any]], Any] = lambda job: job()  # runs a slow question to a person beside the other work

    def call(self, op: dict[str, Any], values: dict[str, Any]) -> Any:
        return self.world.call(op, {**values, "found": self.found()} if "$found." in json.dumps(op.get("args") or {}) else values)

    def found(self) -> dict[str, Any]:
        """What this world calls its own places, such as our mailbox: looked up once, by what they are and not by name."""
        if self._found is None:
            out = {}
            for name, f in (self.map.get("found") or {}).items():
                rows = pick(self.world.call(f, {}), f.get("list") or ".") or []
                row = next((r for r in rows if all(re.fullmatch(str(want), str(pick(r, path))) for path, want in (f.get("where") or {}).items())), None)
                value = pick(row, f["value"])
                out[name] = part(f["take"], value) if value is not None and f.get("take") else value
                if out[name] is None:
                    logger.error("nothing in this world fits what the map calls %r", name)
            self._found = out
        return self._found

    def about(self, person: str | None) -> dict[str, Any]:
        """What the world calls a person and their company, and whether a colleague has asked us to stop."""
        if not person or "/" not in person:
            return {}
        company = person.split("/")[0]
        with self.database.read() as db:
            out = any(r["subject"] != person and r["subject"].startswith(f"{company}/") for r in memory.current(db, "prospect", ("optout",)))
        return {"their_person": self.ref("person", person), "their_company": self.ref("company", company), "colleague_out": out}

    def before(self, op: dict[str, Any], values: dict[str, Any]) -> None:
        """Calls that belong to one action, such as noting the price a message quotes. Made again with the same keys if the action is."""
        for n, b in enumerate(op.get("before") or [], 1):
            if any(values.get(f) not in allowed for f, allowed in b.get("when", {}).items()):
                continue
            rows = (values.get(b["each"]) or []) if "each" in b else [{}]
            for i, row in enumerate(rows, 1):
                if any(v is None for v in row.values()):  # an amount whose use is not known is no quote
                    continue
                full = minor({**values, **row, "key": f"{values['key']}|{n}.{i}"})
                if b.get("once"):  # the same words are the same call, whichever message or state brings them
                    full["key"] = f"once|{b['tool']}|" + digest(fill({k: v for k, v in b["args"].items() if v != "$key"}, translate(b, full)))
                try:
                    self.call(b, full)
                except Taken as e:
                    logger.error("refused: %s", e)
                    with self.database.write() as db:
                        traces.write(db, datetime.now().astimezone(), outcome="not_noted", what=b["tool"], key=values["key"], why=str(e)[:200], tell=True)

    def op(self, name: str) -> Any:
        ops = self.map["operations"]
        return ops.get(name, LOCAL) if name.endswith(".find") else ops[name]

    def address(self, person: str | None) -> str | None:
        with self.database.read() as db:
            row = db.execute("SELECT address FROM addresses WHERE person = ?", (person,)).fetchone()
        return row["address"] if row else person

    def ref(self, place: str, ours: str) -> str | None:
        with self.database.read() as db:
            row = db.execute("SELECT theirs FROM refs WHERE place = ? AND ours = ?", (place, ours)).fetchone()
        return row["theirs"] if row else None


def minor(values: dict[str, Any]) -> dict[str, Any]:
    """The same amount in cents, for a world that counts in them."""
    amount = values.get("amount")
    return {**values, "amount_minor": round(amount * 100)} if isinstance(amount, (int, float)) else values


class Sender:
    """A service that does something once for each key."""

    def __init__(self, door: Door, place: str):
        self.door, self.place = door, place

    def _op(self, kind: str) -> Any:
        return self.door.op(f"{self.place}.send")

    def _done(self, key: str, theirs: Any, said: Any = None, to: str | None = None, asked: str = "", by: str | None = None) -> str:
        with self.door.database.write() as db:
            db.execute("INSERT OR IGNORE INTO refs (place, ours, theirs) VALUES (?,?,?)", (self.place, key, str(theirs)))
            if said is not None:
                db.execute("INSERT OR IGNORE INTO state (name, body) VALUES (?,?)", (f"said|{key}", json.dumps({"from": to, "question": key, "text": str(said), "asked": asked, "by": by})))
        return str(theirs)

    def send(self, *, key: str, to: str, kind: str, text: str, **fields: Any) -> str:
        op = self._op(kind)
        if op == LOCAL:
            return self._done(key, LOCAL)
        values = minor({**fields, **self.door.about(to), "key": key, "to": self.door.address(to), "id": to, "kind": kind, "text": text})
        if fields.get("approval"):
            values["their_approval"] = self.door.ref("approvals", str(fields["approval"]))
        if fields.get("again"):  # refused before, and the owner said yes since: another call than the first
            values["key"] = f"{key}|{fields['again']}"
        self.door.before(op, values)
        answered_by = None
        try:
            body = self.door.call(op, values)
        except Taken:
            other = self.door.found().get(op["instead"]) if op.get("instead") else None
            if not other or other == to:
                raise
            answered_by = str(other)  # nobody here has that name, so the owner is asked
            with self.door.database.read() as db:
                old = db.execute("SELECT body FROM state WHERE name = ?", (f"told|{answered_by}|{_slug(text)}",)).fetchone()
            if old:  # and only once, also when they answer for several people
                return self._done(key, key, json.loads(old["body"]), to, asked=text, by=answered_by)
            body = self.door.call(op, {**values, "id": answered_by})
        if op.get("instead") and answered_by is None and to == self.door.found().get(op["instead"]):
            answered_by = to
        theirs = self._done(key, pick(body, op.get("id")) or key, pick(body, op.get("said")), to, asked=text, by=answered_by)
        if answered_by and (words := pick(body, op.get("said"))):
            with self.door.database.write() as db:
                db.execute("INSERT OR REPLACE INTO state (name, body) VALUES (?,?)", (f"told|{answered_by}|{_slug(text)}", json.dumps(str(words))))
        if op.get("asks"):
            self.door.aside(lambda: self._ask(op["asks"], values))
        return theirs

    def _ask(self, op: dict[str, Any], values: dict[str, Any]) -> None:
        """In some worlds a person answers a question only when it is put to them with another tool. The message has passed every guard
        and is sent, so this puts the question it ends with. What they say comes in like any message of theirs."""
        found, name = re.findall(r"[^.!?\n]+\?", values["text"]), f"asks|{values['id']}"
        with self.door.database.write() as db:
            row = db.execute("SELECT body FROM state WHERE name = ?", (name,)).fetchone()
            put = json.loads(row["body"]) if row else []  # which message each question ended, and its words
            question = next((q.strip() for q in reversed(found) if _slug(q) not in [w for _, w in put]), None)  # nobody is asked the same thing twice
            if not question or values["key"] in [k for k, _ in put] or len(put) >= op.get("limit", 1):
                return
            if control.stopped(db) or people.may_not(db, values["id"], "reply", frozenset()):  # it may have waited behind another question
                return
            db.execute("INSERT INTO state (name, body) VALUES (?,?) ON CONFLICT (name) DO UPDATE SET body = excluded.body", (name, json.dumps([*put, (values["key"], _slug(question))])))
        try:
            said = pick(self.door.call(op, {**values, "question": question}), op.get("said"))
        except (ServiceError, Taken) as e:  # the message itself has gone out; they may still write
            logger.warning("a question was not put: %s", e)
            return
        if said:
            with self.door.database.write() as db:
                db.execute("INSERT OR IGNORE INTO state (name, body) VALUES (?,?)", (f"heard|{values['key']}", json.dumps({"person": values["id"], "text": str(said)})))

    def find(self, key: str) -> Any | None:
        """Our own note that it went through, or theirs. None also when they treat the same key as one call: then we may send again."""
        op, known = self.door.op(f"{self.place}.find"), self.door.ref(self.place, key)
        if known or op == LOCAL:
            return known
        values = {"key": key}
        rows = pick(self.door.call(op, values), op.get("list") or ".")
        for row in rows if isinstance(rows, list) else [rows] if rows else []:
            if all(pick(row, path) == fill(want, values) for path, want in (op.get("where") or {}).items()):
                self._done(key, pick(row, op.get("id")) or key)
                return row
        return None


class Calendar(Sender):
    KEEP_S = 120  # booking asks the calendar again anyway

    def __init__(self, door: Door):
        super().__init__(door, "calendar")
        self._known: tuple[float, list[str]] | None = None

    def free(self) -> list[str]:
        if self._known and time.monotonic() - self._known[0] < self.KEEP_S:
            return self._known[1]
        op = self.door.op("calendar.free")
        rows, out, codes = pick(self.door.call(op, {}), op.get("list") or "."), [], []
        for row in rows if isinstance(rows, list) else []:
            code = read(op, row).get("slot")
            try:
                when = at(op["times"], self.door.begun, code) if op.get("times") else parse_time(str(code))
            except ValueError:
                when = None
            if code is None or when is None:
                logger.warning("the calendar gave a slot that is no time; it is left out")
                continue
            out.append(when.isoformat().replace("+00:00", "Z"))
            codes.append((out[-1], str(code)))
        with self.door.database.write() as db:
            db.executemany("INSERT INTO refs (place, ours, theirs) VALUES ('slot',?,?) ON CONFLICT (place, ours) DO UPDATE SET theirs = excluded.theirs", codes)
        self._known = time.monotonic(), out
        return out

    def send(self, **message: Any) -> str:
        self._known = None
        return super().send(**message, their_slot=self.door.ref("slot", message["slot"]))


class Orders(Sender):
    def __init__(self, door: Door):
        super().__init__(door, "orders")

    def status(self, order_id: str) -> dict[str, Any] | None:
        op = self.door.op("orders.status")
        if op == LOCAL:
            return None
        theirs = self.door.ref("orders", f"pilot_order|{order_id}")
        try:
            found = read(op, self.door.call(op, {"id": order_id, "their_id": theirs or order_id}))
        except Taken:
            return None
        return {k: str(v)[:300] for k, v in found.items()} if found.get("state") else None


class OwnersSide(Sender):
    """The owner and the owner's people. Each kind of note may have its own tool."""

    def __init__(self, door: Door):
        super().__init__(door, "people")

    def _op(self, kind: str) -> Any:
        return self.door.op(f"people.{kind}")


class Board:
    """Shows our records. Each change has a number, so sending one again after a crash is the same call, and going back to an old state is not."""

    def __init__(self, door: Door, place: str):
        self.door, self.place = door, place

    def put(self, id: str, body: dict[str, Any]) -> None:
        op, person = self.door.op(f"{self.place}.put"), id
        if op == LOCAL:
            return
        about = self.door.about(body.get("person"))
        self.door.before(op, {**body, **about, "key": f"{self.place}|{id}"})
        if op.get("per") == "company":
            id, body = self._furthest(op, body)
        if any(body.get(f) not in allowed for f, allowed in op.get("only", {}).items()) or any(body.get(f) in out for f, out in op.get("skip", {}).items()):
            return
        op = op.get("kinds", {}).get(body.get("kind"), op)
        same = {**{k: body.get(k) for k in ("company", "reason")}, "stage": translate(op, body)["stage"]} if op.get("per") else body  # a board with one line a company shows no more than this
        state = hashlib.sha256(json.dumps(same, sort_keys=True).encode()).hexdigest()
        with self.door.database.write() as db:
            old = db.execute("SELECT * FROM puts WHERE place = ? AND id = ?", (self.place, id)).fetchone()
            if op.get("per") and old and old["digest"] == state and old["done"]:
                return  # another person of the company changed, and the company as a whole did not
            n = 1 if old is None else old["n"] + (old["digest"] != state or old["done"])
            db.execute("INSERT INTO puts (place, id, n, digest, done) VALUES (?,?,?,?,0) ON CONFLICT (place, id) DO UPDATE SET n = excluded.n, digest = excluded.digest, done = 0", (self.place, id, n, state))
        address = self.door.address(body.get("person"))
        try:
            values = minor({"amount": 0, **body, **about, "id": id, "key": f"{self.place}|{id}|{n}", "address": address})
            values["text"] = "\n\n".join(dict.fromkeys(x for x in (body.get("why"), body.get("text")) if x)) or f"{str(body.get('kind') or '').replace('_', ' ').capitalize()} for {body.get('person') or body.get('company')}."  # an order has no text of its own
            values["regarding"] = values.get("their_company") or (self.door.ref("company", body["company"]) if body.get("company") else None) or body.get("subject")
            asked = digest(fill({k: v for k, v in op["args"].items() if v != "$key"}, translate(op, values))) if op.get("once") else None
            if asked and (theirs := self.door.ref("asked", asked)):  # the same question is with them already: their answer to it counts for this one too
                with self.door.database.write() as db:
                    db.execute("UPDATE puts SET done = 1 WHERE place = ? AND id = ?", (self.place, id))
                    db.execute("INSERT INTO refs (place, ours, theirs) VALUES (?,?,?) ON CONFLICT (place, ours) DO UPDATE SET theirs = excluded.theirs", (self.place, id, theirs))
                return
            if values.get("reason") is None and (said := op.get("reasons", {}).get(translate(op, body).get("stage"))):
                values["reason"] = said
            answer = self.door.call(op, values)
        except Taken as e:  # one record they will not have must not hold back the others
            logger.error("%s refused record %s: %s", self.place, id, e)
            answer = None
        with self.door.database.write() as db:
            db.execute("UPDATE puts SET done = 1 WHERE place = ? AND id = ?", (self.place, id))
            if self.place == "pipeline" and people.forgotten(db, person):  # the board has their last state, so the address is no longer needed
                _fade(db, person)
            if (verdict := op.get("decided")) and (choice := verdict["values"].get(pick(answer, verdict["path"]))):  # some questions are answered at once
                db.execute("INSERT OR REPLACE INTO state (name, body) VALUES (?,?)", (f"decided|{id}", json.dumps(choice)))
            if theirs := pick(answer, op.get("id")):
                for place, ours in [(self.place, id)] + ([("asked", asked)] if asked else []):
                    db.execute("INSERT INTO refs (place, ours, theirs) VALUES (?,?,?) ON CONFLICT (place, ours) DO UPDATE SET theirs = excluded.theirs", (place, ours, str(theirs)))


    def _furthest(self, op: dict[str, Any], body: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        """For a board with one line for each company: the state of the person who got furthest."""
        with self.door.database.read() as db:
            rows = [dict(r) for r in db.execute("SELECT * FROM pipeline WHERE company = ? ORDER BY person", (body["company"],))]
            place = {r["person"]: (op["rank"].index(s) if (s := translate(op, r)["stage"]) in op["rank"] else -1) for r in rows}
            best = max(rows, key=lambda r: place[r["person"]], default=None)
            if best is None:
                return body["company"], body
            return body["company"], {**{k: best[k] for k in ("person", "company", "product", "stage")}, "reason": shown.reason(db, best)}


def services(door: Door) -> Services:
    return Services(mail=Sender(door, "mail"), orders=Orders(door), calendar=Calendar(door), pipeline=Board(door, "pipeline"), approvals=Board(door, "approvals"), people=OwnersSide(door),
                    posts=Sender(door, "posts") if door.map["operations"].get("posts.send") else None)


# Who is who

def digest(row: Any) -> str:
    return hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()[:24]


def _slug(text: Any) -> str:
    return "-".join(re.findall(r"[a-z0-9]+", str(text).lower())) or "unknown"


def _hash(address: str) -> str:
    return "sha256:" + hashlib.sha256(address.strip().lower().encode()).hexdigest()


def _fade(db: sqlite3.Connection, person: str) -> None:
    row = db.execute("SELECT address FROM addresses WHERE person = ?", (person,)).fetchone()
    if row and not row["address"].startswith("sha256:"):
        db.execute("UPDATE addresses SET address = ? WHERE person = ?", (_hash(row["address"]), person))


def person_at(db: sqlite3.Connection, address: str) -> str | None:
    """Also a person who asked to be forgotten: of them only a fingerprint of the address is left."""
    row = db.execute("SELECT person FROM addresses WHERE lower(address) = lower(?) OR address = ?", (address.strip(), _hash(address))).fetchone()
    return row["person"] if row else None


def _name(db: sqlite3.Connection, person: str) -> str:
    """The same name twice in a company stays two people."""
    n, base = 1, person
    while db.execute("SELECT 1 FROM addresses WHERE person = ?", (person,)).fetchone():
        n += 1
        person = f"{base}-{n}"
    return person


def _refer(db: sqlite3.Connection, place: str, ours: str, theirs: Any) -> None:
    if theirs is not None:
        db.execute("INSERT OR IGNORE INTO refs (place, ours, theirs) VALUES (?,?,?)", (place, ours, str(theirs)))


def meet(db: sqlite3.Connection, address: str | None, their_person: Any = None, their_company: Any = None) -> str:
    """The person behind an address or an id of the world. Somebody new gets an id of ours, and is not in the directory because of that."""
    known = db.execute("SELECT ours FROM refs WHERE place = 'person' AND theirs = ?", (str(their_person),)).fetchone() if their_person else None
    if known:
        return known["ours"]
    if address and (found := person_at(db, address)):
        return found
    if their_person:
        person = _name(db, f"{_slug(their_company or 'unknown')}/{_slug(their_person)}")
        _refer(db, "person", person, their_person)
        _refer(db, "company", person.split("/")[0], their_company)
        if address:
            db.execute("INSERT INTO addresses (person, address) VALUES (?,?)", (person, address.strip()))
        return person
    local, _, domain = address.strip().partition("@")
    person = _name(db, f"{_slug(domain.rpartition('.')[0] or domain or local)}/{_slug(local)}")
    db.execute("INSERT INTO addresses (person, address) VALUES (?,?)", (person, address.strip()))
    return person


def _company_of(p: dict[str, Any], companies: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The company a person belongs to: by its id, by an id that begins with it, or by the name in the address."""
    near = [c for c in companies if c.get("company_id") and (p.get("company_id") == c["company_id"] or re.match(rf"{re.escape(str(c['company_id']))}(?![a-z0-9])", str(p["person_id"]), re.I))]
    if near:
        return max(near, key=lambda c: len(str(c["company_id"])))
    domain = re.sub(r"[^a-z0-9]", "", str(p["address"]).partition("@")[2].lower().rpartition(".")[0])
    names = [(re.sub(r"[^a-z0-9]", "", str(c.get("company") or "").lower()), c) for c in companies]
    same = [c for name, c in names if min(len(name), len(domain)) >= 4 and (name.startswith(domain) or domain.startswith(name))]
    return same[0] if len(same) == 1 else None


def take_directory(door: Door) -> int:
    """Take over companies and people we do not know yet. Returns how many people are new."""
    op = door.op("directory.list")
    if op == LOCAL:
        return 0
    rows, cursor = [], None
    for _ in range(MAX_PAGES):
        answer = door.call(op, {"cursor": cursor})
        rows += [r for r in pick(answer, op.get("list") or ".") or [] if isinstance(r, dict)]
        cursor = pick(answer, op.get("next"))
        if not cursor:
            break
    found = [read(op, row) for row in rows]
    if joined := op.get("join"):  # companies in one list and people in another
        others = [read(joined, r) for r in pick(door.call(joined, {}), joined.get("list") or ".") or [] if isinstance(r, dict)]
        found = [{**c, **p} for p in others if p.get("person_id") and p.get("address") and (c := _company_of(p, found))]
    new = 0
    with door.database.write() as db:
        for p in found:
            if not p.get("address") or not (p.get("company") or p.get("company_id")):
                logger.warning("a directory row without address or company is left out")
                continue
            if person_at(db, str(p["address"])):
                continue
            company = _slug(p.get("company_id") or p["company"])
            old = db.execute("SELECT body FROM directory WHERE company = ?", (company,)).fetchone()
            card = json.loads(old["body"]) if old else {"name": p.get("company") or company, **{k[5:]: v for k, v in p.items() if k.startswith("card.")}, "people": []}
            person = _name(db, f"{company}/{_slug(p.get('person_id') or p.get('name') or str(p['address']).partition('@')[0])}")
            db.execute("INSERT INTO addresses (person, address) VALUES (?,?)", (person, str(p["address"]).strip()))
            _refer(db, "person", person, p.get("person_id"))
            _refer(db, "company", company, p.get("company_id"))
            if not people.forgotten(db, person):
                card["people"].append({"id": person, **{k: p[k] for k in ("name", "role") if p.get(k)}})
            db.execute("INSERT INTO directory (company, body, source) VALUES (?,?,?) ON CONFLICT (company) DO UPDATE SET body = excluded.body", (company, json.dumps(card), f"world:{company}"))
            new += 1
    return new
