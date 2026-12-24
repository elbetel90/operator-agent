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
from typing import Any, Callable

from .. import people
from ..clock import parse_time
from ..db import Database
from ..mcp import McpClient, McpError
from ..redact import scrub
from ..services import ServiceError, Services, Taken
from . import mapping
from .mapping import LOCAL, fill, pick, read, translate

logger = logging.getLogger("operator_agent.world")
UNSURE = {408, 425, 429}  # below 500, and still no clear no
MAX_PAGES = 50


class World:
    """Calls tools, and sorts what comes back into an answer, a clear no, or "nobody knows"."""

    def __init__(self, client: McpClient, alive: Callable[[str], None] = lambda _: None):
        self.client, self.alive = client, alive

    def call(self, op: dict[str, Any], values: dict[str, Any]) -> Any:
        self.alive(op["tool"])
        try:
            body, wrong = self.client.ask(op["tool"], fill(op.get("args") or {}, translate(op, values)))
        except McpError as e:
            raise ServiceError(f"{op['tool']}: {e}") from None
        error = body.get("error") if isinstance(body, dict) else None
        if wrong or error:
            code = error.get("code") if isinstance(error, dict) else error if isinstance(error, str) else None
            status = body.get("status") if isinstance(body, dict) else None
            said = f"{op['tool']}: {scrub(str(code or 'error'))[:60]}"
            if code in op.get("refused", ()) or isinstance(status, int) and 400 <= status < 500 and status not in UNSURE:
                raise Taken(said)
            raise ServiceError(said)
        if any(pick(body, path) == value for path, value in op.get("refused_when", {}).items()):
            raise Taken(f"{op['tool']}: refused")
        return body


class Door:
    """What the services share: the world, the map in force and our database."""

    def __init__(self, world: World, database: Database, m: dict[str, Any]):
        self.world, self.database, self.map = world, database, m

    def op(self, name: str) -> Any:
        return self.map["operations"][name]

    def address(self, person: str | None) -> str | None:
        with self.database.read() as db:
            row = db.execute("SELECT address FROM addresses WHERE person = ?", (person,)).fetchone()
        return row["address"] if row else person

    def ref(self, place: str, ours: str) -> str | None:
        with self.database.read() as db:
            row = db.execute("SELECT theirs FROM refs WHERE place = ? AND ours = ?", (place, ours)).fetchone()
        return row["theirs"] if row else None


class Sender:
    """A service that does something once for each key."""

    def __init__(self, door: Door, place: str):
        self.door, self.place = door, place

    def _op(self, kind: str) -> Any:
        return self.door.op(f"{self.place}.send")

    def _done(self, key: str, theirs: Any, said: Any = None, to: str | None = None) -> str:
        with self.door.database.write() as db:
            db.execute("INSERT OR IGNORE INTO refs (place, ours, theirs) VALUES (?,?,?)", (self.place, key, str(theirs)))
            if said is not None:
                db.execute("INSERT OR IGNORE INTO state (name, body) VALUES (?,?)", (f"said|{key}", json.dumps({"from": to, "question": key, "text": str(said)})))
        return str(theirs)

    def send(self, *, key: str, to: str, kind: str, text: str, **fields: Any) -> str:
        op = self._op(kind)
        if op == LOCAL:
            return self._done(key, LOCAL)
        body = self.door.world.call(op, {**fields, "key": key, "to": self.door.address(to), "id": to, "kind": kind, "text": text})
        return self._done(key, pick(body, op.get("id")) or key, pick(body, op.get("said")), to)

    def find(self, key: str) -> Any | None:
        """Our own note that it went through, or theirs. None also when they treat the same key as one call: then we may send again."""
        op, known = self.door.op(f"{self.place}.find"), self.door.ref(self.place, key)
        if known or op == LOCAL:
            return known
        values = {"key": key}
        rows = pick(self.door.world.call(op, values), op.get("list") or ".")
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
        rows, out = pick(self.door.world.call(op, {}), op.get("list") or "."), []
        for row in rows if isinstance(rows, list) else []:
            try:
                out.append(parse_time(str(read(op, row)["slot"])).isoformat().replace("+00:00", "Z"))
            except (KeyError, ValueError):
                logger.warning("the calendar gave a slot that is no time; it is left out")
        self._known = time.monotonic(), out
        return out

    def send(self, **message: Any) -> str:
        self._known = None
        return super().send(**message)


class Orders(Sender):
    def __init__(self, door: Door):
        super().__init__(door, "orders")

    def status(self, order_id: str) -> dict[str, Any] | None:
        op = self.door.op("orders.status")
        if op == LOCAL:
            return None
        theirs = self.door.ref("orders", f"pilot_order|{order_id}")
        try:
            found = read(op, self.door.world.call(op, {"id": order_id, "their_id": theirs or order_id}))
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
        op = self.door.op(f"{self.place}.put")
        if op == LOCAL or any(body.get(f) not in allowed for f, allowed in op.get("only", {}).items()):
            return
        digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        with self.door.database.write() as db:
            old = db.execute("SELECT * FROM puts WHERE place = ? AND id = ?", (self.place, id)).fetchone()
            n = 1 if old is None else old["n"] + (old["digest"] != digest or old["done"])
            db.execute("INSERT INTO puts (place, id, n, digest, done) VALUES (?,?,?,?,0) ON CONFLICT (place, id) DO UPDATE SET n = excluded.n, digest = excluded.digest, done = 0", (self.place, id, n, digest))
        address = self.door.address(body.get("person"))
        try:
            answer = self.door.world.call(op, {**body, "id": id, "key": f"{self.place}|{id}|{n}", "address": address})
        except Taken as e:  # one record they will not have must not hold back the others
            logger.error("%s refused record %s: %s", self.place, id, e)
            answer = None
        with self.door.database.write() as db:
            db.execute("UPDATE puts SET done = 1 WHERE place = ? AND id = ?", (self.place, id))
            if self.place == "pipeline" and people.forgotten(db, id):  # the board has their last state, so the address is no longer needed
                _fade(db, id)
            if theirs := pick(answer, op.get("id")):
                db.execute("INSERT INTO refs (place, ours, theirs) VALUES (?,?,?) ON CONFLICT (place, ours) DO UPDATE SET theirs = excluded.theirs", (self.place, id, str(theirs)))


def services(door: Door) -> Services:
    return Services(mail=Sender(door, "mail"), orders=Orders(door), calendar=Calendar(door), pipeline=Board(door, "pipeline"), approvals=Board(door, "approvals"), people=OwnersSide(door))


# Who is who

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


def meet(db: sqlite3.Connection, address: str) -> str:
    """The person behind an address. Somebody new gets an id, and is not in the directory because of that."""
    if known := person_at(db, address):
        return known
    local, _, domain = address.strip().partition("@")
    person = _name(db, f"{_slug(domain.rpartition('.')[0] or domain or local)}/{_slug(local)}")
    db.execute("INSERT INTO addresses (person, address) VALUES (?,?)", (person, address.strip()))
    return person


def take_directory(door: Door) -> int:
    """Take over companies and people we do not know yet. Returns how many people are new."""
    op = door.op("directory.list")
    if op == LOCAL:
        return 0
    rows, cursor = [], None
    for _ in range(MAX_PAGES):
        answer = door.world.call(op, {"cursor": cursor})
        rows += [r for r in pick(answer, op.get("list") or ".") or [] if isinstance(r, dict)]
        cursor = pick(answer, op.get("next"))
        if not cursor:
            break
    new = 0
    with door.database.write() as db:
        for row in rows:
            p = read(op, row)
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
            if not people.forgotten(db, person):
                card["people"].append({"id": person, **{k: p[k] for k in ("name", "role") if p.get(k)}})
            db.execute("INSERT INTO directory (company, body, source) VALUES (?,?,?) ON CONFLICT (company) DO UPDATE SET body = excluded.body", (company, json.dumps(card), f"world:{company}"))
            new += 1
    return new
