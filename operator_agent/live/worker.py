"""The worker: takes the events the front door wrote down, runs the operator on them, and calls the world.

One process does all the work and all the sending. So after a restart a message that was "being sent"
can only be ours, and it is looked up with the service before anything is sent again.
"""

from __future__ import annotations

import json
import logging
import queue
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from .. import control, exports, traces
from ..clock import VirtualClock, parse_duration, parse_time
from ..db import Database
from ..front_door import forget as front_forget
from ..front_door.store import Store, beat
from ..front_door.tools import newest
from ..importer import Importer, Unreadable, as_text
from ..lead import questions
from ..mcp import McpClient, McpError, safe
from ..model import Answer, Model, ModelError
from ..openrouter import SpendLimit
from ..registry import store as registry
from ..runtime import Operator
from ..services import ServiceError, Taken
from . import mapping, pages, services
from .runs import DOOR, folder, stop_event

logger = logging.getLogger("operator_agent.worker")
AGAIN_S = 30  # between two tries at something that failed, and between two looks at work that waits
TRIES = 5
STEPS = 5  # of a start


def beside() -> Callable[[Callable[[], Any]], None]:
    """One line of work beside the main one, for questions that a person takes long to answer. It ends with us; what was cut short is looked up after the restart."""
    jobs: queue.SimpleQueue = queue.SimpleQueue()

    def loop() -> None:
        while True:
            job = jobs.get()
            try:
                job()
            except Exception:  # the row stays as it is and is looked up again
                logger.exception("a question beside the work failed")
    threading.Thread(target=loop, daemon=True, name="beside").start()
    return jobs.put


class Alive:
    """A model that tells the supervisor we are still at work each time it is asked."""

    def __init__(self, model: Model, sign: Callable[[str], None]):
        self.model, self.sign = model, sign

    def complete(self, *, tier: str, system: str, prompt: str) -> Answer:
        self.sign("asking a model")
        try:
            return self.model.complete(tier=tier, system=system, prompt=prompt)
        except SpendLimit as e:  # the work waits; what needs no model goes on
            logger.error("spending limit: %s", e)
            raise ModelError("the spending limit is reached") from None


class Fresh:
    """Hooks that look at the market's time just before a send. A round of model calls takes a while, and quiet hours may have begun."""

    def __init__(self, run: Run, hooks: Any):
        self.run, self.hooks = run, hooks

    def point(self, name: str, **context: Any) -> None:
        if name == "before_send":
            self.run.tick()
        if self.hooks:
            self.hooks.point(name, **context)


class Run:
    """One session of the market."""

    def __init__(self, local: Path, session: dict[str, Any], model: Model, m: dict[str, Any], sign: Callable[[str], None], *, connect: Callable[..., McpClient] = McpClient, hooks: Any = None,
                 aside: Callable[[Callable[[], Any]], Any] | None = None):
        self.aside = aside
        self.id, self.map, self.local, self.sign, self.hooks = session["id"], m, local, sign, hooks
        self.body = json.loads(session["body"])
        self.folder = folder(local, self.id)
        self.database, self.model, self.connect = Database(self.folder / "operator.sqlite"), Alive(model, sign), connect
        begun = self.get("begun") or self._iso(self.body.get("virtual_now")) or self._iso(datetime.now().astimezone().isoformat())
        self.set("begun", begun)
        self.clock = VirtualClock(parse_time(self.get("now") or begun))
        self.seen = time.monotonic(), self.clock.now()  # when we last heard the market's time
        self.polled: dict[int, float] = {}
        self.finished: set[str] = set()  # events that need no second look
        self.client: McpClient | None = None
        self.open(m)

    def open(self, m: dict[str, Any]) -> None:
        url, headers = mapping.door(m, self.body)
        if self.client:
            self.client.close()
        self.map, self.client = m, self.connect(url, None, headers=headers)
        self.door = services.Door(services.World(self.client, self.sign, m.get("answers")), self.database, m, parse_time(self.get("begun")))
        self.op = Operator(self.database, self.model, self.clock, services.services(self.door), hooks=Fresh(self, self.hooks), clean_outside=self._clean)
        if self.aside:
            self.door.aside = self.op.outbox.aside = self.aside
        self.importer = Importer(self.database, self.model, self.clock, self.op.ingest)
        self.op.recover()

    def _clean(self, names: set[str]) -> None:
        front_forget.clean(self.local, names)
        exports.clean(self.database, self.folder / "memory")

    # Small things that have to survive a restart

    def get(self, name: str) -> Any:
        with self.database.read() as db:
            row = db.execute("SELECT body FROM state WHERE name = ?", (name,)).fetchone()
        return json.loads(row["body"]) if row else None

    def set(self, name: str, body: Any) -> None:
        with self.database.write() as db:
            db.execute("INSERT INTO state (name, body) VALUES (?,?) ON CONFLICT (name) DO UPDATE SET body = excluded.body", (name, json.dumps(body)))

    @staticmethod
    def _iso(text: Any) -> str | None:
        try:
            return parse_time(str(text)).isoformat().replace("+00:00", "Z")
        except ValueError:
            return None

    def trace(self, outcome: str, **body: Any) -> None:
        with self.database.write() as db:
            traces.write(db, self.clock.now(), outcome=outcome, **body)

    def stopped(self) -> bool:
        with self.database.read() as db:
            return control.stopped(db)

    # Time

    def tick(self) -> None:
        """Move the clock to the market's time, as far as the map says how to know it."""
        clock = self.map["clock"]
        if clock == mapping.LOCAL:
            return
        if "rate" in clock:
            self.to(self.seen[1] + timedelta(seconds=(time.monotonic() - self.seen[0]) * clock["rate"]), heard=False)
        elif time.monotonic() - self.polled.get(-1, float("-inf")) >= clock.get("every", 60):
            self.polled[-1] = time.monotonic()
            if now := self._iso(mapping.pick(self._try(clock), clock.get("now") or "now")):
                self.to(parse_time(now))

    def _try(self, op: dict[str, Any], values: dict[str, Any] | None = None) -> Any:
        """A call that may fail without harm: it is made again soon."""
        try:
            return self.door.call(op, values or {})
        except (ServiceError, Taken) as e:
            logger.warning("%s", e)
            return None

    def to(self, when: datetime, heard: bool = True) -> None:
        if heard:
            self.seen = time.monotonic(), max(when, self.seen[1])
        if when > self.clock.now():
            self.clock.advance_to(when)
            self.set("now", self.clock.iso())

    # The start

    def begin(self) -> None:
        """Entries, directory and brief, once. Each part may be repeated after a crash."""
        done = self.get("ready") or []
        written = self._pages()
        sold = ", ".join(map(str, self.body["products"])) if isinstance(self.body.get("products"), list) else ""
        text = "\n\n".join(x for x in (as_text(self.body.get("brief") or ""), f"Goal: {as_text(self.body['goal'])}" if self.body.get("goal") else "",
                                       f"Products to sell in this run: {sold}" if sold and written else "", pages.words(written)) if x)
        client = str(self.body.get("client_name") or "")
        for name, step in (("entries", lambda: self.importer.seed(client, text)), ("directory", lambda: services.take_directory(self.door)),
                           ("brief", lambda: self._brief(text, client)), ("proofs", lambda: self._proofs(written, self.get("begun"), "start")), ("terms", lambda: self._terms_of(client))):
            if name not in done:
                logger.info("start: %s", name)
                result = step()
                done.append(name)
                self.set("ready", done)
                logger.info("start: %s done (%s)", name, result)

    def _pages(self) -> dict[str, dict[str, str]]:
        """The owner's pages as they were at the start, also after a restart."""
        if (kept := self.get("pages")) is None:
            self.set("pages", kept := pages.fetch(self.door))
        return kept

    def _change(self, kind: str, entry: dict[str, Any], key: str, at: str, start: bool = False) -> None:
        self.op.ingest({"type": "owner_change", "channel": "console", "key": key, "at": at, "change": {"kind": kind, "entry": entry}, "note": f"{kind} {entry['id']}: {(entry.get('lineage') or {}).get('why') or entry.get('source') or ''}", "said_in": key.split("|")[0], "at_start": start})

    def _products(self) -> list[dict[str, Any]]:
        return [b for (kind, _), b in self.importer.current().items() if kind == "product"]

    def _proofs(self, written: dict[str, dict[str, str]], at: str, source: str) -> int:
        changed = pages.add_to(self.door, written, self._products())
        for entry in changed:
            self._change("product", entry, f"{source}|proofs|{entry['id']}", at, start=source == "start")
        return len(changed)

    def _terms_of(self, client: str) -> int:
        """What the connection sets for an owner we do not know: the rules they work by with us, and how to reach them."""
        entries = self.importer.current()
        owner = next((b for (kind, _), b in entries.items() if kind == "owner"), None)
        if owner is None or self.importer.is_ours(owner["id"]):
            return 0
        at, n = self.get("begun"), max((b["number"] for (kind, _), b in entries.items() if kind == "rule"), default=0)
        for r in self.map.get("rules") or []:
            old = entries.get(("rule", r["id"]))
            n += old is None
            self._change("rule", {"scope": "business", "number": old["number"] if old else n, "owner": owner["id"], "source": "set for this connection", **r}, f"start|terms|{r['id']}", at, start=True)
        if (id := self.door.found().get("owner_person")) and id not in [p["id"] for p in owner["people"]]:
            owner["people"].append({"id": id, "role": "The owner", "knows": ["what needs approval", "rules written down nowhere", "whatever the others cannot answer"]})
            owner["lineage"] = {"changed_by": "owner", "why": "The owner can be asked here."}
            self._change("owner", owner, "start|terms|owner", at, start=True)
        return len(self.map.get("rules") or [])

    def _brief(self, text: str, client: str) -> int:
        """A brief nobody can read must not stop the run for good: after some tries we go on with the entries we have, and say so."""
        try:
            return self.importer.take(text, source="brief", at=self.get("begun"), client=client, start=True) if text else 0
        except Unreadable as e:
            tries = (self.get("brief tries") or 0) + 1
            self.set("brief tries", tries)
            if tries < 3:
                raise ModelError(str(e)[:200]) from None
            logger.error("the brief could not be read in %d tries", tries)
            self.trace("brief_not_read", why=str(e)[:200], tell=True)
            return 0

    # Events

    def take(self, rows: list[dict[str, Any]]) -> int:
        """Take events in the order of the market's time. One we cannot place is kept and reported, and tried again with a new map."""
        with self.database.read() as db:
            seen = {r["id"]: r["state"] for r in db.execute("SELECT id, state FROM taken")}
        fresh = [(self._iso(r["body"].get("virtual_now")) or self.clock.iso(), n, r) for n, r in enumerate(rows) if seen.get(r["id"]) not in ("done", "refused")]
        done = 0
        for at, _, r in sorted(fresh, key=lambda x: x[:2]):
            how = (self.map.get("events") or {}).get(r["body"].get("kind"))
            if how is None:
                if seen.get(r["id"]) != "unplaced":
                    logger.error("event %s: the map has no kind %r", r["id"], r["body"].get("kind"))
                    self._mark(r["id"], "unplaced", str(r["body"].get("kind")))
                continue
            self.to(parse_time(at))
            try:
                self._place(r["id"], at, how, r["body"].get("payload"))
                self._mark(r["id"], "done")
                done += 1
                logger.info("event %s: %s", r["id"], how["type"])
            except (KeyError, TypeError, ValueError, AttributeError, Unreadable) as e:  # its shape is not what the map says
                tries = int(self._note(r["id"]) or 0) + 1
                logger.error("event %s: cannot be used (%s), try %d; it has %s", r["id"], type(e).__name__, tries, mapping.shape(r["body"].get("payload")))
                self._mark(r["id"], "refused" if tries >= TRIES else "failed", str(tries))
        return done

    def _mark(self, id: str, state: str, note: str | None = None) -> None:
        with self.database.write() as db:
            db.execute("INSERT INTO taken (id, state, note) VALUES (?,?,?) ON CONFLICT (id) DO UPDATE SET state = excluded.state, note = excluded.note", (id, state, note))
            if state in ("done", "refused"):
                self.finished.add(id)
            if state in ("unplaced", "refused"):
                traces.write(db, self.clock.now(), outcome="event_not_placed", key=id, why=state, tell=True)

    def _note(self, id: str) -> str | None:
        with self.database.read() as db:
            row = db.execute("SELECT note FROM taken WHERE id = ? AND state = 'failed'", (id,)).fetchone()
        return row["note"] if row else None

    def _place(self, id: str, at: str, how: dict[str, Any], payload: Any) -> None:
        """Their event as one of ours. Only named fields are read, and only the map gives an event the owner's authority."""
        e = {**mapping.read(how, payload), **(how.get("set") or {})}
        kind = how["type"]
        if kind == "ignore":
            return
        if missing := [f for f in mapping.NEEDS[kind] if e.get(f) in (None, "") and not (f == "address" and e.get("their_person"))]:
            raise ValueError(missing)
        event: dict[str, Any] = {"type": kind, "key": id, "at": at, "channel": "console" if kind in mapping.CONSOLE else "world"}
        if kind == "reply":
            if how.get("known_only") and not (e.get("their_person") and self._ours("person", e["their_person"])) or how.get("known_only") and self._heard(self._ours("person", e["their_person"]), e["text"]):
                return
            with self.database.write() as db:
                event |= {"prospect": services.meet(db, e.get("address"), e.get("their_person"), e.get("their_company")), "text": str(e["text"])}
            if (subject := str(e.get("subject") or "").strip()) and subject.lower() not in event["text"].lower():
                event["text"] = f"{subject}\n\n{event['text']}"
        elif kind in ("owner_says", "owner_sets"):
            if kind == "owner_sets":
                e["text"] = self._sets(id, at, how, e)
            found = self.importer.take(str(e["text"]), source=id, at=at)
            if left := self.importer.left(id) if found else str(e["text"]):  # a question or a wish is for the lead
                self.op.ingest({**event, "type": "owner_message", "text": left})
            if kind == "owner_sets":  # an old page must not bring the old number back
                self._price(f"{id}|again", at, e)
            return
        elif kind == "owner_decision":
            approval = e.get("approval") or self._ours("approvals", e.get("their_approval"))
            event |= {k: e[k] for k in ("decision", "text", "why") if e.get(k)} | {"approval": int(approval)}
        elif kind == "people_answer":
            event |= {"channel": "people", "text": str(e["text"])} | self._asked(e)
        else:
            event |= {k: str(e[k]) for k in ("order", "state", "note") if e.get(k)}
        self.op.ingest(event)

    def _price(self, key: str, at: str, e: dict[str, Any]) -> dict[str, Any] | None:
        """Set a price the owner's event gives as a number. No model has to read it, so it holds at once. Returns the price in force."""
        live = [p for p in self._products() if p["status"] == "live"]
        product = next((p for p in live if p["id"] == e.get("product")), live[0] if len(live) == 1 and not e.get("product") else None)
        if product is None:
            return None
        purpose = str(e.get("purpose") or product["prices"][0]["purpose"])
        price = next((x for x in product["prices"] if purpose in (x["purpose"], *x["purpose"].split("-"))), None)
        if price is None:
            return None
        if (cents := e.get("amount_minor")) is not None and int(cents) > 0 and price["amount"] != int(cents) / 100:
            price["amount"] = int(cents) / 100 if int(cents) % 100 else int(cents) // 100
            product["lineage"] = {"changed_by": "owner", "why": f"The owner's words: {str(e['text'])[:400]}"}
            self._change("product", product, f"{key}|price", at)
            with self.database.write() as db:
                db.execute("INSERT INTO stated (kind, id, path, at) VALUES ('product',?,?,?) ON CONFLICT (kind, id, path) DO UPDATE SET at = MAX(at, excluded.at)", (product["id"], f"prices.{price['purpose']}.amount", at))
        return price

    def _sets(self, id: str, at: str, how: dict[str, Any], e: dict[str, Any]) -> str:
        """The owner changed something. Numbers count at once, the world's own copy is brought up to date, and the pages are read again."""
        price = self._price(id, at, e)
        if price is None and e.get("amount_minor") is not None:
            logger.error("event %s: no product or price of ours fits it", id)
            self.trace("owner_price_not_placed", key=id, tell=True)
        kept = {**(how.get("otherwise") or {}), **(self.get("kept") or {}), **{k: int(e[k]) if str(e[k]).isdigit() else e[k] for k in how.get("otherwise") or {} if e.get(k) is not None}}
        self.set("kept", kept)
        self._rules_with(how.get("rules") or [], kept, id, at)
        if price:
            key = "|".join(str(x) for x in ("set", id, price["amount"], *kept.values()))  # other values are another call, and not a repeat of a refused one
            try:
                self.door.before({"before": how.get("then")}, services.minor({**e, **kept, "amount": price["amount"], "key": key}))
            except ServiceError as err:
                if not getattr(err, "answered", False):
                    raise
                logger.error("event %s: the world did not take the change: %s", id, err)  # a clear answer: everything behind this event must not wait for it
                self.trace("owner_change_not_taken", key=id, why=str(err)[:200], tell=True)
        old, new = self._pages(), pages.fetch(self.door)
        fresh = {k: p for k, p in new.items() if p["text"] != old.get(k, {}).get("text")}
        if fresh:
            self._proofs(new, at, id)
            self.set("pages", new)
            self.set(f"fresh|{id}", fresh)  # a second try sees the same text
        return "\n\n".join(x for x in (str(e["text"]), pages.words(self.get(f"fresh|{id}") or {})) if x)

    def _rules_with(self, rules: list[dict[str, Any]], numbers: dict[str, Any], id: str, at: str) -> None:
        """A number the owner sets may be one our code can hold to. The map says which rule it makes."""
        entries = self.importer.current()
        owner = next((b for (kind, _), b in entries.items() if kind == "owner"), None)
        for r in rules:
            value, old = numbers.get(r["with"]), entries.get(("rule", r["id"]))
            if not value or owner is None:
                continue
            number = old["number"] if old else max((b["number"] for (kind, _), b in entries.items() if kind == "rule"), default=0) + 1
            check = {k: value if v == f"${r['with']}" else v for k, v in r["check"].items()}
            if old and old["check"] == check:
                continue
            self._change("rule", {"scope": "business", "number": number, "owner": owner["id"], "source": f"the owner's change {id}", "id": r["id"], "text": r["text"].replace(f"${r['with']}", str(value)), "check": check}, f"{id}|rule|{r['id']}", at)

    def decisions(self) -> int:
        """The owner's answers to what waits: those that came back with the question, and those we have to ask for."""
        with self.database.read() as db:
            open_ = [(str(r["id"]), t["theirs"] if t else None) for r in db.execute("SELECT id FROM approvals WHERE status = 'waiting' ORDER BY id").fetchall()
                     for t in [db.execute("SELECT theirs FROM refs WHERE place = 'approvals' AND ours = ?", (str(r["id"]),)).fetchone()]]
        op, found = self.map["operations"].get("approvals.status"), 0
        look = bool(op) and time.monotonic() - self.polled.get(-2, float("-inf")) >= op.get("every", 15)
        if look and open_:
            self.polled[-2] = time.monotonic()
        for ours, theirs in open_:
            choice = self.get(f"decided|{ours}")
            if choice is None and look and theirs:
                choice = mapping.read(op, self._try(op, {"id": ours, "their_id": theirs})).get("decision")
            if choice in ("approve", "refuse"):
                found += self.op.ingest({"type": "owner_decision", "channel": "console", "key": f"decided|{ours}", "approval": int(ours), "decision": choice})
        return found

    def _heard(self, person: str | None, text: Any) -> bool:
        """The same words came by the other way already."""
        with self.database.read() as db:
            old = [r["text"] for r in db.execute("SELECT text FROM messages WHERE person = ? AND direction = 'in'", (person,))]
        words = " ".join(str(text).split()).lower()
        return any(words in " ".join(t.split()).lower() for t in old)

    def _ours(self, place: str, theirs: Any) -> str | None:
        with self.database.read() as db:
            row = db.execute("SELECT ours FROM refs WHERE place = ? AND theirs = ?", (place, str(theirs))).fetchone()
        return row["ours"] if row else None

    def _asked(self, e: dict[str, Any]) -> dict[str, Any]:
        """Which question of ours this answers. Without an id it is the oldest open one to that person."""
        key = e.get("question") or self._ours("people", e.get("their_question"))
        with self.database.read() as db:
            who = services.person_at(db, str(e["from"])) or str(e["from"]) if e.get("from") else None
            asked = [q for q in questions(db) if q["key"] == key or key is None and q["to"] == who and q["answer"] is None]
        return {"question": asked[0]["key"], "from": who or asked[0]["to"]} if asked else {"question": key, "from": who}

    def poll(self) -> int:
        """What the market does not deliver and we have to fetch. The rows become events like the others."""
        found = 0
        for n, p in enumerate(self.map.get("polls") or []):
            if time.monotonic() - self.polled.get(n, float("-inf")) < p.get("every", 60):
                continue
            self.polled[n] = time.monotonic()
            rows = mapping.pick(self._try(p), p.get("list") or ".")
            ids = p["id"] if isinstance(p["id"], list) else [p["id"]]
            found += self.take([{"id": f"poll|{n}|" + ("|".join(str(mapping.pick(r, i)) for i in ids) if any(mapping.pick(r, i) is not None for i in ids) else services.digest(r)), "body": {"kind": p["kind"], "payload": r, "virtual_now": mapping.pick(r, p.get("at"))}}
                                for r in rows if isinstance(r, dict)] if isinstance(rows, list) else [])
        return found

    def answers(self) -> int:
        """Answers that came back with the question itself."""
        return self._theirs() + self._peoples()

    def _theirs(self) -> int:
        """What prospects said to a question put to them. The same words again tell us nothing new."""
        with self.database.read() as db:
            said = [(r["name"], json.loads(r["body"])) for r in db.execute("SELECT * FROM state WHERE name LIKE 'heard|%' ORDER BY rowid").fetchall()]
        new = sum(self.op.ingest({"type": "reply", "channel": "world", "key": name, "prospect": b["person"], "text": b["text"]}) for name, b in said if not self._heard(b["person"], b["text"]))
        with self.database.write() as db:
            db.executemany("DELETE FROM state WHERE name = ?", [(name,) for name, _ in said])
        return new

    def _peoples(self) -> int:
        """Answers of the owner's people."""
        with self.database.read() as db:
            said = [(r["name"], json.loads(r["body"])) for r in db.execute("SELECT * FROM state WHERE name LIKE 'said|%' ORDER BY rowid").fetchall()]
        said = self._owners_words(said)
        new = sum(self.op.ingest({"type": "people_answer", "channel": "people", "key": f"answer|{name}", **body}) for name, body in said if body["question"].startswith("question|"))
        with self.database.write() as db:
            db.executemany("DELETE FROM state WHERE name = ?", [(name,) for name, _ in said])
        return new

    def _owners_words(self, said: list[tuple[str, dict[str, Any]]]) -> list[tuple[str, dict[str, Any]]]:
        """What the owner answered becomes entries, read in one go. The map says who the owner is; nobody else's answer is taken this way."""
        theirs = [(name, b) for name, b in said if b.get("by") and b["question"].startswith("question|")]
        out = [(name, {k: v for k, v in b.items() if k != "asked"}) for name, b in said]
        if not theirs:
            return out
        source = f"answers|{theirs[0][0]}|{len(theirs)}"
        try:
            self.importer.take("\n\n".join(b["text"] for _, b in theirs), source=source, at=self.clock.iso(), plan=False, asked="\n".join(f"{n}. {b['asked']}" for n, (_, b) in enumerate(theirs, 1)))
        except Unreadable as e:  # then the lead reads them, as it does for everybody else
            logger.error("the owner's answers could not be read: %s", str(e)[:200])
            return out
        read = {name for name, _ in theirs}
        return [(name, {**b, "read": True} if name in read else b) for name, b in out]

    # The work

    def heartbeat(self) -> bool:
        """One when it is due. After a gap there is one for now, not one for each that was missed."""
        with self.database.read() as db:
            owner = next(iter(registry.entries(db, "owner")), None)
        last = self.get("heartbeat")
        if owner is None or last and self.clock.now() < parse_time(last) + parse_duration(owner["heartbeat_every"]):
            return False
        self.op.ingest({"type": "heartbeat", "key": f"heartbeat|{self.clock.iso()}"})
        try:
            services.take_directory(self.door)
        except (ServiceError, Taken) as e:  # the next heartbeat looks again
            logger.warning("%s", e)
        self.set("heartbeat", self.clock.iso())
        return True

    def waiting(self) -> bool:
        with self.database.read() as db:
            return db.execute("SELECT 1 FROM events WHERE status IN ('new', 'running') AND arrived = 1 UNION ALL SELECT 1 FROM outbox WHERE status IN ('approved', 'sending') UNION ALL SELECT 1 FROM puts WHERE done = 0 LIMIT 1").fetchone() is not None

    def retry(self) -> None:
        """When time moves with events only, a send that failed would wait for the next event. So it is tried again after a real pause."""
        if self.map["clock"] == mapping.LOCAL:
            with self.database.write() as db:
                db.execute("UPDATE outbox SET not_before = NULL WHERE attempts > 0 AND status IN ('approved', 'sending')")

    def news(self, rows: list[dict[str, Any]]) -> int:
        """Everything that came in since we last looked."""
        self.tick()
        return self.take(rows) + self.poll() + self.answers() + self.decisions() + self.heartbeat()


class Worker:
    def __init__(self, local: Path, model: Callable[[], Model], *, map_path: Path = mapping.PATH, connect: Callable[..., McpClient] = McpClient, hooks: Any = None, idle_s: float = 1.0,
                 aside: Callable[[Callable[[], Any]], Any] | None = None):
        self.aside = aside  # runs a slow question to a person beside the other work; without it everything is done in line
        self.local, self.make_model, self.map_path, self.connect, self.hooks, self.idle_s = local, model, map_path, connect, hooks, idle_s
        self.store, self.stopping = Store(local / DOOR), threading.Event()
        self.run: Run | None = None
        self.model: Model | None = None
        self.map: tuple[float, Any, list[str]] | None = None
        self.body, self.last_work, self.pause_until, self.said = None, float("-inf"), 0.0, ""

    def sign(self, doing: str) -> None:
        beat(self.store, "worker", doing)

    def say(self, doing: str) -> None:
        """Log a state once, not at every turn."""
        self.sign(doing)
        if doing != self.said:
            logger.info("%s", doing)
            self.said = doing

    def _session(self) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        with self.store.transaction() as db:
            s = newest(db)
            if s is None:
                return None, [], [], []
            over = self.run.finished if self.run and self.run.id == s["id"] else set()
            new = [r["seq"] for r in db.execute("SELECT seq, id FROM events WHERE session IN (?, '') AND body != '{}' ORDER BY seq", (s["id"],)).fetchall() if r["id"] not in over]
            events = [{"id": r["id"], "body": json.loads(r["body"])} for n in new for r in db.execute("SELECT id, body FROM events WHERE seq = ?", (n,))]
            return dict(s), events, [dict(r) for r in db.execute("SELECT * FROM stops WHERE session = ?", (s["id"],))], [dict(r) for r in db.execute("SELECT * FROM console WHERE session = ? ORDER BY seq", (s["id"],))]

    def _map(self, session: dict[str, Any]) -> Any | None:
        """The map in force, or None while something in it is missing. Read again when the file or the session changes."""
        changed = self.map_path.stat().st_mtime
        if self.map is None or self.map[0] != changed or self.body != session["body"]:
            try:
                m = mapping.load(self.map_path)
            except (ValueError, OSError) as e:
                m, wrong = None, [f"the map cannot be read: {type(e).__name__}"]
            else:
                tools, url = None, mapping.door(m, json.loads(session["body"]))[0]
                if not safe(url):
                    wrong = ["door: the session brought no address at the paths named there"]
                else:
                    client = self.connect(url, None, headers=mapping.door(m, json.loads(session["body"]))[1])
                    try:
                        tools = client.tools()
                    finally:
                        client.close()
                    (self.local / "world-tools.json").write_text(json.dumps(tools, indent=1))
                    wrong = mapping.problems(m, tools)
            self.map, self.body = (changed, m, wrong), session["body"]
            (self.local / "map-problems.json").write_text(json.dumps(wrong, indent=1))
            for w in wrong:
                logger.error("map: %s", w)
            if self.run and not wrong:
                self.run.body = json.loads(session["body"])
                self.run.open(m)
        return None if self.map[2] else self.map[1]

    def turn(self) -> bool:
        """One look at everything. True when there was something to do."""
        session, events, stops, console = self._session()
        if session is None:
            self.say("no session yet")
            return False
        if self.run and self.run.id != session["id"]:
            logger.info("a newer session has started")
            self.run = self.map = None
        if time.monotonic() < self.pause_until:
            self.sign("waiting after a failure")
            return False
        m = self._map(session)
        if m is None:
            self.say("waiting for the map: see `python -m operator_agent.live check`")
            return False
        if self.run is None:
            if self.model is None:
                self.model = self.make_model()
            self.run = Run(self.local, session, self.model, m, self.sign, connect=self.connect, hooks=self.hooks, aside=self.aside)
            starts = (self.run.get("starts") or 0) + 1
            self.run.set("starts", starts)
            self.run.trace("started" if starts == 1 else "restarted", number=starts)
            logger.info("run %s: start number %d", session["id"], starts)
        run = self.run
        self._orders(run, stops, console)
        if run.stopped():
            self.say("stopped")  # events stay with the front door, in order, until the owner's console starts us again
            return False
        self.sign("at work")
        if len(run.get("ready") or []) < STEPS:
            run.begin()
            run.heartbeat()  # the lead starts before the first event moves the clock
            events = self._session()[1]  # reading the brief takes time, and mail may have come meanwhile
        new = run.news(events)
        again = run.waiting() and time.monotonic() - self.last_work >= AGAIN_S
        if again:
            run.retry()
        if new or again:
            run.op.work(lambda: self._news(run))
            self.last_work = time.monotonic()
            return True
        self.say("waiting for events")
        return False

    def _orders(self, run: Run, stops: list[dict[str, Any]], console: list[dict[str, Any]]) -> None:
        for s in stops:
            run.op.ingest(stop_event(s))
        for c in console:  # only this machine can write there
            run.op.ingest({**json.loads(c["body"]), "channel": "console", "key": f"console|{c['seq']}"})

    def _news(self, run: Run) -> int:
        """Asked between two steps of the work. What belongs to a newer session is left for the next turn."""
        session, events, stops, console = self._session()
        if session is None or session["id"] != run.id:
            return 0
        self._orders(run, stops, console)
        return 0 if run.stopped() else run.news(events)

    def loop(self) -> None:
        while not self.stopping.is_set():
            try:
                busy = self.turn()
            except (ServiceError, Taken, McpError, ModelError) as e:  # the outside is down, or may not be used now
                logger.error("%s: %s; again in %d s", type(e).__name__, e, AGAIN_S)
                self.pause_until, busy = time.monotonic() + AGAIN_S, False
                if self.run is None:
                    self.map = None
            if not busy:
                self.stopping.wait(self.idle_s)

