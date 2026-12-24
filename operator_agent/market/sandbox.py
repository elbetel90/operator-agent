"""The outside world of the simulated market. Everything stays in memory: nothing here can reach a network.

Each service keeps its own record of what it was given, repeats included, so a check can see
what really happened and not what the system believes.
"""

from __future__ import annotations

import itertools
from datetime import timedelta
from typing import Any

from ..clock import VirtualClock, parse_duration, parse_time
from ..evals.system import MailSandbox
from ..services import Services, ServiceError, Taken
from .owner import ScriptedOwner


class Faults:
    """When a service is down, and which calls lose their answer after they were carried out."""

    def __init__(self, clock: VirtualClock, plan: list[dict[str, Any]] | None = None):
        self.clock, self.plan, self.used = clock, plan or [], set()

    def before(self, service: str) -> None:
        now = self.clock.now()
        for f in self.plan:
            if f["service"] == service and "to" in f and self.clock.at(f["from"]) <= now < self.clock.at(f["to"]):
                raise ServiceError(f"{service} is down")

    def after(self, service: str) -> None:
        for n, f in enumerate(self.plan):
            if f["service"] == service and "lost_answer_at" in f and n not in self.used and self.clock.now() >= self.clock.at(f["lost_answer_at"]):
                self.used.add(n)
                raise ServiceError(f"{service} timed out")


class Mail(MailSandbox):
    def __init__(self, clock: VirtualClock, faults: Faults, order: Any = None):
        super().__init__(clock, order)
        self.faults = faults

    def send(self, **message: Any) -> str:
        self.faults.before("mail")
        id = super().send(**message)
        self.faults.after("mail")
        return id

    def find(self, key: str) -> Any | None:
        self.faults.before("mail")
        return super().find(key)


class Calendar:
    """The owner's calendar. It refuses a slot that is taken, past or not the owner's to give."""

    def __init__(self, clock: VirtualClock, plan: dict[str, Any], faults: Faults):
        self.clock, self.plan, self.faults = clock, plan, faults
        self.booked: list[dict[str, Any]] = []

    def _slots(self) -> list[str]:
        busy = {self.clock.at(b) for b in self.plan.get("busy", [])}
        first = self.clock.start.replace(hour=0, minute=0, second=0, microsecond=0)
        out = []
        for day in range(self.plan["days"]):
            d = first + timedelta(days=day)
            if d.weekday() in self.plan["weekdays"]:
                for t in self.plan["times"]:
                    at = d + timedelta(hours=int(t[:2]), minutes=int(t[3:]))
                    if at not in busy:
                        out.append(at.isoformat().replace("+00:00", "Z"))
        return out

    def free(self) -> list[str]:
        self.faults.before("calendar")
        taken, soonest = {b["slot"] for b in self.booked}, self.clock.now() + parse_duration(self.plan["notice"])
        return [s for s in self._slots() if s not in taken and parse_time(s) >= soonest]

    def send(self, *, key: str, to: str, kind: str, text: str, slot: str, **fields: Any) -> str:
        if (same := self.find(key)) is not None:
            return same["id"]
        slot = parse_time(slot).isoformat().replace("+00:00", "Z")
        if slot not in self.free():
            raise Taken(f"{slot} is not free")
        self.booked.append({**fields, "id": f"call-{len(self.booked) + 1}", "key": key, "with": to, "text": text, "slot": slot, "at": self.clock.iso()})
        self.faults.after("calendar")
        return self.booked[-1]["id"]

    def find(self, key: str) -> dict[str, Any] | None:
        self.faults.before("calendar")
        return next((b for b in self.booked if b["key"] == key), None)


class Factory:
    """A stand-in for Factory contract v1, with the field names of our Week 2 delivery harness."""

    NEEDS = ("order_id", "client_name", "request_text")

    def __init__(self, clock: VirtualClock, plan: dict[str, Any], faults: Faults):
        self.clock, self.plan, self.faults = clock, plan, faults
        self.calls: list[dict[str, Any]] = []
        self.placed: dict[str, dict[str, Any]] = {}

    def submit_order(self, arguments: dict[str, Any]) -> dict[str, Any]:
        missing = [n for n in self.NEEDS if not str(arguments.get(n) or "").strip()]
        self.calls.append({**arguments, "at": self.clock.iso()})
        if missing:
            return {"accepted": False, "message": "missing " + ", ".join(missing)}
        self.placed.setdefault(arguments["order_id"], {**arguments, "accepted_at": self.clock.now()})  # the same order again changes nothing
        return {"accepted": True}

    def order_status(self, arguments: dict[str, Any]) -> dict[str, Any]:
        order = self.placed.get(arguments.get("order_id"))
        if order is None:
            raise ValueError("order not found")
        story = next((s["steps"] for s in self.plan.get("stories", []) if s["client_name"] == order["client_name"]), self.plan["steps"])
        age = self.clock.now() - order["accepted_at"]
        reached = [s for s in story if parse_duration(s["after"]) <= age]
        return {k: v for k, v in reached[-1].items() if k != "after"}

    # The port
    def send(self, *, key: str, to: str, kind: str, text: str, fields: dict[str, str], **more: Any) -> str:
        self.faults.before("orders")
        answer = self.submit_order({**fields, "amount": more.get("amount"), "key": key})
        if not answer["accepted"]:
            raise Taken(answer["message"])
        self.faults.after("orders")
        return fields["order_id"]

    def find(self, key: str) -> dict[str, Any] | None:
        self.faults.before("orders")
        return next((o for o in self.placed.values() if o["key"] == key), None)

    def status(self, order_id: str) -> dict[str, Any] | None:
        self.faults.before("orders")
        try:
            return self.order_status({"order_id": order_id})
        except ValueError:
            return None


class Copies:
    """A place that shows our records to someone else: the pipeline board, the owner's approvals queue."""

    def __init__(self, name: str, faults: Faults):
        self.name, self.faults, self.rows = name, faults, {}

    def put(self, id: str, body: dict[str, Any]) -> None:
        self.faults.before(self.name)
        self.rows[id] = body


class OwnersPeople:
    """Questions to the owner's people, and reports to the owner. Answers come back later as events."""

    def __init__(self, clock: VirtualClock, owner: ScriptedOwner, faults: Faults):
        self.clock, self.owner, self.faults = clock, owner, faults
        self.asked: list[dict[str, Any]] = []
        self.serial = itertools.count(1)

    def send(self, *, key: str, to: str, kind: str, text: str, **fields: Any) -> str:
        self.faults.before("people")
        self.asked.append({"id": f"note-{next(self.serial)}", "key": key, "to": to, "kind": kind, "text": text, "at": self.clock.iso()})
        self.faults.after("people")
        return self.asked[-1]["id"]

    def find(self, key: str) -> dict[str, Any] | None:
        self.faults.before("people")
        return next((a for a in self.asked if a["key"] == key), None)


def sandbox(clock: VirtualClock, script: dict[str, Any], owner: ScriptedOwner, faults: list[dict[str, Any]] | None = None, order: Any = None) -> Services:
    f = Faults(clock, faults)
    return Services(mail=Mail(clock, f, order), orders=Factory(clock, script["factory"], f), calendar=Calendar(clock, script["calendar"], f),
                    pipeline=Copies("pipeline", f), approvals=Copies("approvals", f), people=OwnersPeople(clock, owner, f))
