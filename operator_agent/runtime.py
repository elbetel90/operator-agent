"""The whole system: take in events, run agents, send what may be sent, and carry on after a restart."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from . import events, traces
from .clock import VirtualClock
from .db import Database
from .executor import Executor
from .model import Model
from .outbox import KEY_SWITCH, Outbox, due_follow_ups, follow_up_key
from .registry import store
from .services import Services

MAX_ROUNDS = 200


class NoHooks:
    def point(self, name: str, **context: Any) -> None:
        pass


class Operator:
    def __init__(self, database: Database, model: Model, clock: VirtualClock, services: Services, *,
                 hooks: Any = None, guards_off: frozenset[str] = frozenset()):
        self.database, self.clock, self.services = database, clock, services
        self.hooks, self.guards_off = hooks or NoHooks(), guards_off
        self.outbox = Outbox(database, clock, guards_off)
        self.executor = Executor(database, model, clock, self.outbox, self.hooks)

    def ingest(self, event: dict[str, Any]) -> bool:
        """Record an event and what it changes at once, together. False when it was seen before."""
        with self.database.write() as db:
            seq = events.ingest(db, event, self.clock.iso())
            if seq is None:
                return False
            if event["type"] == "owner_change":
                self._owner_change(db, event, seq)
            elif event["type"] == "owner_decision":
                self._by_code(db, seq, "owner_decision", self.outbox.decide(db, event))
            elif event["type"] == "heartbeat":
                self._by_code(db, seq, "heartbeat", self._sweep(db, event))
            elif event["type"] == "reply":  # they wrote, so the follow-up that was planned is off
                db.execute("UPDATE pipeline SET next_step = 'answer', next_at = NULL, follow_ups = 0 WHERE person = ?", (event.get("prospect"),))
        self.hooks.point("event_acked", to=event.get("prospect"))
        return True

    def _by_code(self, db: sqlite3.Connection, seq: int, name: str, result: Any) -> None:
        db.execute("UPDATE events SET status = 'done', handler = 'code' WHERE seq = ?", (seq,))
        traces.write(db, self.clock.now(), outcome=name, event=seq, result=result)

    def _owner_change(self, db: sqlite3.Connection, event: dict[str, Any], seq: int) -> None:
        """The new entry applies from this moment, to what is already waiting as well."""
        change = event["change"]
        result = store.put(db, change["kind"], change["entry"], at=self.clock.iso(), source=f"event:{seq}")
        traces.write(db, self.clock.now(), outcome="entry_changed" if result.ok else "entry_refused", event=seq,
                     entry=f"{result.kind}:{result.id}@{result.version}", errors=result.errors)
        if result.ok:
            self.outbox.recheck(db)

    def _sweep(self, db: sqlite3.Connection, event: dict[str, Any]) -> Any:
        """Start each follow-up that is due. Two sweeps name the same follow-up alike, so it starts once."""
        started = []
        for r in due_follow_ups(db, self.clock.now()):
            number = r["follow_ups"] + 1
            key = "due|" + follow_up_key(db, r["person"], number)
            if KEY_SWITCH in self.guards_off:
                key += f"|{event.get('key')}"
            if events.ingest(db, {"type": "follow_up_due", "prospect": r["person"], "number": number, "key": key}, self.clock.iso()):
                started.append(r["person"])
        return {"follow_ups_started": started} if started else "nothing to do"

    def work(self) -> None:
        for _ in range(MAX_ROUNDS):
            if not self.executor.work() + self.outbox.send_due(self.services, self.hooks):
                return
        raise RuntimeError("the work does not settle")

    def recover(self) -> None:
        self.executor.recover()  # sends that were cut short are looked up in `send_due`

    def tables(self) -> dict[str, list[dict[str, Any]]]:
        """Everything the checks and reports read."""
        with self.database.read() as db:
            out = {t: [dict(r) for r in db.execute(f"SELECT * FROM {t} ORDER BY rowid")]
                   for t in ("outbox", "approvals", "pipeline", "memory", "traces")}
        out["traces"] = [{**r, **json.loads(r["body"]), "outcome": r["outcome"]} for r in out["traces"]]
        return out
