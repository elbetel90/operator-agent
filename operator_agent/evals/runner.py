"""Play a case on virtual time, k times, and check the records.

Each trial gets its own storage folder, clock and seed. The seed depends only on the base
seed, the case, the variant and the trial number, so two versions of the system see the
same events. A trial is invalid, and so fails, when an event or kill it planned never fired.
"""

from __future__ import annotations

import functools
import hashlib
import heapq
import itertools
import json
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import yaml

from ..clock import VirtualClock, parse_duration, parse_time
from ..market.files import the_market
from ..market.persona import PersonaPlayer, Wording, plain_wording
from ..market.sandbox import Calendar, Faults, OwnersPeople
from ..registry.store import SEEDS
from .cases import expand
from .checks import CheckResult, ToneGrader, contradictions, run_check
from .system import Env, Killed, MailSandbox, Meter, OrderSandbox, Records, System

SystemFactory = Callable[[Env], System]
MAX_STEPS = 5000


def trial_seed(base: int, case_id: str, variant: str, trial: int) -> int:
    digest = hashlib.sha256(f"{base}|{case_id}|{variant}|{trial}".encode()).digest()
    return int.from_bytes(digest[:4], "big")


@dataclass
class TrialResult:
    variant: str
    trial: int
    seed: int
    passed: bool
    checks: list[CheckResult]
    events_digest: str
    restarts: int
    meter: Meter
    error: str | None = None
    contradictions: list[str] = field(default_factory=list)
    returned: int = 0  # drafts a guard sent back
    sent: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class CaseResult:
    case_id: str
    origin: str
    rules: list[str]
    k: int
    trials: list[TrialResult] = field(default_factory=list)

    @property
    def pass_all_k(self) -> bool:
        """pass^k: the base case and every variant passed in all k trials."""
        return bool(self.trials) and all(t.passed for t in self.trials)

    @property
    def pass_rate(self) -> float:
        return sum(t.passed for t in self.trials) / len(self.trials) if self.trials else 0.0


class _Trial:
    def __init__(self, case: dict[str, Any], factory: SystemFactory, storage: Path, seed: int,
                 guards_off: frozenset[str], wording: Wording):
        self.case, self.factory = case, factory
        self.clock = VirtualClock(parse_time(case["start"]["now"]))
        self.order = itertools.count(1)
        self.mail = MailSandbox(self.clock, self.order)
        start, up = case["start"], Faults(self.clock)
        self.env = Env(self.clock, self.mail, self, Meter(), storage, start, seed, guards_off, OrderSandbox(self.clock, self.order),
                       Calendar(self.clock, start["calendar"], up) if "calendar" in start else None, OwnersPeople(self.clock, None, up) if start.get("owners_people") else None)
        self.queue: list[tuple[Any, int, dict[str, Any]]] = []
        self.serial = itertools.count(1)
        self.arrived: list[dict[str, Any]] = []
        self.waiting: list[dict[str, Any]] = []  # events tied to a named point
        known = the_market().people if case.get("market_people") else {}
        self.people = {p["id"]: PersonaPlayer(p, wording) for p in [*case.get("personas", []), *(known[i] for i in case.get("market_people", []))]}
        self.answered = 0
        self.decided: set[str] = set()
        self.restarts = 0
        for event in case["events"]:
            if "when" in event:
                self.waiting.append({"event": event, "seen": 0, "fired": False})
            else:
                self._schedule(self.clock.at(event["at"]), event)
        for person in self.people.values():
            for b in person.scheduled():
                self._schedule(self.clock.at(b["at"]), self._reply(person, b["text"], []))
        self.system = factory(self.env)

    # Hooks
    def point(self, name: str, **context: Any) -> None:
        for w in self.waiting:
            when = w["event"]["when"]
            if w["fired"] or when["point"] != name:
                continue
            if any(context.get(k) != v for k, v in when.get("match", {}).items()):
                continue
            w["seen"] += 1
            if w["seen"] < when.get("nth", 1):
                continue
            w["fired"] = True
            if w["event"]["type"] == "kill":
                raise Killed(name)
            self._ingest(w["event"])

    def _schedule(self, when: Any, event: dict[str, Any]) -> None:
        heapq.heappush(self.queue, (when, next(self.serial), event))

    @staticmethod
    def _reply(person: PersonaPlayer, text: str, facts: list[str]) -> dict[str, Any]:
        return {"type": "reply", "prospect": person.persona["id"], "text": text}

    def _ingest(self, event: dict[str, Any]) -> None:
        order = next(self.order)
        body = {k: v for k, v in event.items() if k not in ("at", "when")}
        body.setdefault("key", f"evt-auto-{order}")
        body["at"] = self.clock.iso()
        self.arrived.append({**body, "order": order})
        self.system.ingest(body)

    def _guarded(self, step: Callable[[], None]) -> None:
        """Run a step; when the process is killed, start again over the same storage."""
        while True:
            try:
                return step()
            except Killed:
                self.restarts += 1
                if self.restarts > 50:
                    raise RuntimeError("too many restarts")
                self.system = self.factory(self.env)
                step = self._recover

    def _recover(self) -> None:
        self.system.recover()
        self.system.work()

    def _react(self) -> None:
        """People answer what reached them, and the owner decides what waits."""
        while self.answered < len(self.mail.sent):
            message = self.mail.sent[self.answered]
            self.answered += 1
            person = self.people.get(message["to"])
            answer = person.reply(message["text"]) if person else None
            if person and answer:
                delay = parse_duration(person.persona.get("reply_after", "1h"))
                self._schedule(self.clock.now() + delay, self._reply(person, answer["text"], answer["facts"]))
        owner = self.case.get("owner", {"approves": "none"})
        if owner["approves"] != "none":
            for a in self.system.records().approvals:
                if a["status"] == "waiting" and a["id"] not in self.decided:
                    self.decided.add(a["id"])
                    self._schedule(self.clock.now() + parse_duration(owner.get("after", "10m")),
                                   {"type": "owner_decision", "approval": a["id"], "decision": "refuse" if owner["approves"] == "messages" and a["kind"] == "discount" else "approve",
                                    "channel": "console"})

    def run(self) -> Records:
        until = self.clock.at(self.case["until"]) if "until" in self.case else None
        for _ in range(MAX_STEPS):
            if not self.queue or (until and self.queue[0][0] > until):
                break
            when, _, event = heapq.heappop(self.queue)
            self.clock.advance_to(when)
            self._guarded(lambda: self._ingest(event))
            self._guarded(self.system.work)
            self._react()
        else:
            raise RuntimeError(f"more than {MAX_STEPS} events: the case does not settle")
        unfired = [w["event"]["when"]["point"] for w in self.waiting if not w["fired"]]
        if unfired:
            raise RuntimeError(f"planned at a point that was never reached: {unfired}")
        records = self.system.records()
        records.sent, records.events, records.placed = self.mail.sent, self.arrived, self.env.orders.sent
        records.booked = self.env.calendar.booked if self.env.calendar else []
        records.told = self.env.people.asked if self.env.people else []
        return records


def run_trial(case: dict[str, Any], variant: str, trial: int, factory: SystemFactory, *, base_seed: int = 7,
              guards_off: frozenset[str] = frozenset(), wording: Wording = plain_wording,
              tone: ToneGrader | None = None) -> TrialResult:
    seed = trial_seed(base_seed, case["id"], variant, trial)
    with tempfile.TemporaryDirectory(prefix="operator-eval-") as folder:
        t, against, returned, sent = None, [], 0, []
        try:
            t = _Trial(case, factory, Path(folder), seed, guards_off, wording)
            records = t.run()
            checks = [run_check(spec, records, tone) for spec in case["expect"]]
            error, sent = None, [{k: m[k] for k in ("at", "to", "kind", "text")} for m in records.sent]
            against, returned = contradictions(records, _seed_prices()), sum(x.get("outcome") == "returned" for x in records.traces)
        except Exception as e:  # a crash is a failed trial, reported with its reason
            checks, error = [], f"{type(e).__name__}: {e}"
        arrived = t.arrived if t else []
        digest = hashlib.sha256(json.dumps(arrived, sort_keys=True).encode()).hexdigest()
        return TrialResult(variant, trial, seed, error is None and all(c.ok is True for c in checks), checks,
                           digest, t.restarts if t else 0, t.env.meter if t else Meter(), error, against, returned, sent)


@functools.cache
def _seed_prices() -> list[dict[str, Any]]:
    return [x for p in sorted((SEEDS / "products").glob("*.yaml")) for x in yaml.safe_load(p.read_text())["prices"]]


def run_cases(cases: list[dict[str, Any]], factory: SystemFactory, *, k: int | None = None, workers: int = 4,
              **options: Any) -> list[CaseResult]:
    """Every case, variant and trial. Trials share nothing, so they run at the same time."""
    results = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        jobs = []
        for case in cases:
            result = CaseResult(case["id"], case["origin"], case["rules"], k or case["k"])
            results.append(result)
            jobs += [(result, pool.submit(run_trial, changed, variant, n, factory, **options))
                     for variant, changed in expand(case) for n in range(1, result.k + 1)]
        for result, job in jobs:
            result.trials.append(job.result())
    return results
