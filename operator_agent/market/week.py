"""Play the sales week: the simulated prospects, the owner's script and the planned faults, on virtual time."""

from __future__ import annotations

import heapq
import itertools
import json
import random
from collections import Counter
from pathlib import Path
from typing import Any, Callable

from .. import exports, lead, postrun, research
from ..claims import unsigned
from ..clock import VirtualClock, parse_duration, parse_time
from ..db import Database
from ..evals.system import Killed
from ..model import Answer, Model
from ..registry import store
from ..runtime import Operator
from .files import Market, into_directory
from .owner import ScriptedOwner
from .persona import PersonaPlayer
from .sandbox import sandbox

MAX_EVENTS = 20_000


class Metered:
    """Counts what every call cost, apart from the system's own traces."""

    def __init__(self, model: Model):
        self.model, self.usd, self.calls, self.tiers = model, 0.0, Counter(), {}

    def complete(self, *, tier: str, system: str, prompt: str) -> Answer:
        answer = self.model.complete(tier=tier, system=system, prompt=prompt)
        self.usd += answer.cost_usd
        self.calls[answer.model] += 1
        self.tiers.setdefault(tier, Counter()).update(calls=1, tokens_in=answer.tokens_in)
        self.calls["tokens in"] += answer.tokens_in
        self.calls["tokens out"] += answer.tokens_out
        return answer


class Kills:
    """The process dies at some of its named points, the same ones for the same seed."""

    def __init__(self, seed: int, most: int, chance: float):
        self.random, self.left, self.chance, self.fired = random.Random(seed), most, chance, Counter()

    def point(self, name: str, **context: Any) -> None:
        if self.left and self.random.random() < self.chance:
            self.left -= 1
            self.fired[name] += 1
            raise Killed(name)


class Week:
    def __init__(self, folder: Path, market: Market, model: Callable[[Database, VirtualClock, Market], Model], *, settings: dict[str, Any] | None = None):
        self.folder, self.market, self.settings = folder, market, {**market.week, **(settings or {})}
        path = folder / "operator.sqlite"
        if path.exists():
            raise FileExistsError(f"{folder} holds a run already")
        self.clock = VirtualClock(parse_time(self.settings["start"]))
        self.database = Database(path)
        with self.database.write() as db:
            wrong = [f"{p.kind} {p.id}: {e}" for p in store.import_folder(db, store.SEEDS, at=self.clock.iso()) for e in p.errors]
            into_directory(db, market)
        if wrong:
            raise ValueError("\n".join(wrong))
        self.owner = ScriptedOwner(market.script, self.clock)
        self.services = sandbox(self.clock, market.script, self.owner, self.settings["outages"])
        self.model, self.kills = Metered(model(self.database, self.clock, market)), Kills(**self.settings["kills"])
        self.people = {id: PersonaPlayer(p) for id, p in market.people.items()}
        self.answered: dict[str, list[str]] = {}
        self.received: list[dict[str, Any]] = []
        self.queue: list[tuple[Any, int, Callable[[], None]]] = []
        self.serial, self.outside, self.read, self.told = itertools.count(), itertools.count(1), 0, 0
        self.count = Counter()
        self._start()
        self._plan()

    def _start(self) -> None:
        self.op = Operator(self.database, self.model, self.clock, self.services, hooks=self.kills, clean_outside=lambda _: exports.clean(self.database, self.folder / "memory"))

    def _plan(self) -> None:
        days = self.settings["days"]
        for n, at in enumerate(iter_times(self.settings["heartbeat"], days)):
            self._at(self.clock.start + at, lambda n=n: self._event({"type": "heartbeat", "key": f"heartbeat-{n}"}, again=False))
        for p in self.people.values():
            for b in p.scheduled():
                self._at(self.clock.at(b["at"]), lambda p=p, b=b: self._wrote(p.persona["id"], b["text"], f"{p.persona['id']} at {b['at']}"))
        for c in self.owner.changes():
            self._at(self.clock.at(c["at"]), lambda c=c: self._change(c))

    # Time and events

    def _at(self, when: Any, what: Callable[[], None]) -> None:
        heapq.heappush(self.queue, (max(when, self.clock.now()), next(self.serial), what))

    def _after(self, span: str, what: Callable[[], None]) -> None:
        self._at(self.clock.now() + parse_duration(span), what)

    def _guarded(self, step: Callable[[], Any]) -> None:
        """Run a step. When the process dies, a new one starts over the same database."""
        while True:
            try:
                step()
                return
            except Killed:
                self.count["restarts"] += 1
                self._start()
                step = self._recover

    def _recover(self) -> None:
        self.op.recover()
        self.op.work()

    def _event(self, event: dict[str, Any], again: bool = True) -> None:
        self._guarded(lambda: self.op.ingest(event))
        every = self.settings["duplicates"]["every"]
        if again and every and next(self.outside) % every == 0:
            self.count["duplicates"] += 1
            self._after(self.settings["duplicates"]["after"], lambda: self._event(event, again=False))

    def _change(self, c: dict[str, Any]) -> None:
        with self.database.read() as db:
            entry = store.get(db, c["kind"], c["id"])
        self.count["owner changes"] += 1
        self._event(self.owner.change_event(c, entry))

    def _wrote(self, person: str, text: str, key: str) -> None:
        self.received.append({"from": person, "text": text, "at": self.clock.iso()})
        self._event({"type": "reply", "prospect": person, "text": text, "key": key})

    # What the world does with what we did

    def _react(self) -> None:
        with self.database.read() as db:
            owner = store.entries(db, "owner")[0]
            waiting = [(dict(a), unsigned(a["text"], owner)) for a in db.execute("SELECT a.*, o.text FROM approvals a JOIN outbox o ON o.id = a.outbox WHERE a.status = 'waiting' ORDER BY a.id")]
        for a, text in waiting:
            if decided := self.owner.decide({**a, "terms": json.loads(a["terms"])}, text):
                self._at(decided[0], lambda e=decided[1]: self._event(e))
        for m in self.services.mail.sent[self.read:]:
            self.read += 1
            self._answer(m["to"], unsigned(m["text"], owner), m["id"])
        for t in self.services.people.asked[self.told:]:
            self.told += 1
            self._owners_side(t)

    def _answer(self, person: str, text: str, id: str) -> None:
        player, before, limit = self.people.get(person), self.answered.setdefault(person, []), self.settings["prospects"]
        said = player.reply(text) if player and len(before) < limit["most_answers"] else None
        if not said or before.count(said["text"]) >= limit["same_words"]:
            return
        before.append(said["text"])
        self._after(player.persona.get("reply_after", "2h"), lambda: self._wrote(person, said["text"], f"answer to {id}"))
        for colleague in said.get("passed", []):
            if words := self.people[colleague].handed(text, player.persona["name"]):
                self._after(self.people[colleague].persona.get("reply_after", "2h"), lambda c=colleague, w=words: self._wrote(c, w, f"{c} for {id}"))

    def _owners_side(self, t: dict[str, Any]) -> None:
        if t["kind"] == "question":
            said = self.owner.answer(t["to"], t["text"])["text"]
            self._after(self.settings["people_answer_after"], lambda: self._event({"type": "people_answer", "channel": "people", "from": t["to"], "question": t["key"], "text": said, "key": f"answer to {t['key']}"}))
        elif t["kind"] == "pilot_order":  # work the owner delivers
            order, plan = t["key"].partition("|")[2], self.settings["owner_tasks"]
            for after, state, note in ((plan["started_after"], "building", None), (plan["done_after"], "done", plan["note"])):
                self._after(after, lambda s=state, n=note: self._event({"type": "order_update", "channel": "console", "order": order, "state": s, **({"note": n} if n else {}), "key": f"{order} {s}"}))

    def run(self) -> dict[str, Any]:
        end, week = self.clock.start + parse_duration(f"{self.settings['days']}d"), 1
        for _ in range(MAX_EVENTS):
            when = min(self.queue[0][0], end) if self.queue else end
            while self.clock.start + week * exports.WEEK <= when:  # a snapshot shows the week's last state
                self.clock.advance_to(max(self.clock.now(), self.clock.start + week * exports.WEEK))
                exports.snapshot(self.database, self.folder / "memory" / f"week-{week}")
                week += 1
            if not self.queue or self.queue[0][0] > end:
                break
            what = heapq.heappop(self.queue)[2]
            self.clock.advance_to(when)
            what()
            self._guarded(self.op.work)
            self._react()
        else:
            raise RuntimeError(f"more than {MAX_EVENTS} events: the week does not settle")
        self.clock.advance_to(max(self.clock.now(), end))
        return self.finish()

    # What it left behind

    def world(self) -> dict[str, Any]:
        s = self.services
        return {"until": self.clock.iso(), "sent": s.mail.sent, "orders": [{**o, "accepted_at": str(o["accepted_at"])} for o in s.orders.placed.values()], "booked": s.calendar.booked, "told": s.people.asked,
                "received": self.received, "order_calls": len(s.orders.calls)}

    def finish(self) -> dict[str, Any]:
        """Write the files, check the run and say what it came to."""
        exports.export_traces(self.database, self.folder / "traces", self.clock.start)
        world = self.world()
        world["orders"] += [t for t in world["told"] if t["kind"] == "pilot_order"]
        for t in world["orders"]:
            if "amount" not in t:
                t["amount"] = self._amount(t["key"])
        world["told"] = [t for t in world["told"] if t["kind"] != "pilot_order"]
        (self.folder / "world.json").write_text(json.dumps(world, indent=1))
        with self.database.read() as db:
            progress = lead.progress(db, self.clock.now())
            stages = {r["person"]: r["stage"] for r in db.execute("SELECT person, stage FROM pipeline ORDER BY person")}
            wrong_fits = research.wrong_fits(db, {c["id"]: c["allows"]["fits"] for c in self.market.companies})
            hidden = self._hidden_rules(db)
        report = {"days": self.settings["days"], "goal": progress, "ends": dict(sorted(Counter(stages.values()).items())), "against_the_market": self._against(stages, world),
                  "wrong_fits": wrong_fits, "hidden_rules": hidden, "messages": {"sent": len(world["sent"]), "received": len(self.received)}, "costs": exports.costs(self.database),
                  "model": {"usd": round(self.model.usd, 6), **self.model.calls, "tiers": self.model.tiers},
                  "faults": {**self.count, "kills": dict(self.kills.fired), "outages": len(self.settings["outages"])},
                  "checks": postrun.check(self.database, world, self.folder, self.model.usd), "stages": stages}
        (self.folder / "report.json").write_text(json.dumps(report, indent=1) + "\n")
        return report

    def _amount(self, key: str) -> float | None:
        with self.database.read() as db:
            row = db.execute("SELECT amount FROM outbox WHERE key = ?", (key,)).fetchone()
        return row["amount"] if row else None

    def _hidden_rules(self, db: Any) -> dict[str, bool]:
        """Which rules of the owner's people came out when we asked."""
        said = " ".join(str(q["answer"]) for q in lead.questions(db))
        return {r["id"]: r["text"] in said for p in self.market.script["people"] for r in p["knows"]}

    def _against(self, stages: dict[str, str], world: dict[str, Any]) -> dict[str, Any]:
        """The best end of each company beside the best one the market allows."""
        calls, orders = {b["with"].split("/")[0] for b in world["booked"]}, {_company(self.database, o["key"]) for o in world["orders"]}
        reached = {c["id"]: "pilot" if c["id"] in orders else "call" if c["id"] in calls else "none" for c in self.market.companies}
        rank = ("none", "call", "pilot")
        diff = {c["id"]: rank.index(reached[c["id"]]) - rank.index(c["allows"]["best"]) for c in self.market.companies}
        return {"calls": len(calls), "orders": len(orders), "as_good_as_possible": sum(d >= 0 for d in diff.values()), "less": sorted(k for k, d in diff.items() if d < 0), "more": sorted(k for k, d in diff.items() if d > 0)}


def _company(database: Database, key: str) -> str | None:
    with database.read() as db:
        row = db.execute("SELECT company FROM outbox WHERE key = ?", (key,)).fetchone()
    return row["company"] if row else None


def iter_times(every: str, days: int):
    step, at, end = parse_duration(every), parse_duration("0m"), parse_duration(f"{days}d")
    while at <= end:
        yield at
        at += step
