"""The practice run on the market's own timetable: it does not wait for us, and a question to a person takes twenty seconds.

Time is simulated, so six minutes pass in a moment. What the market saw on 25 December 2026: the first mail at once, a step every
two minutes, and nothing done after 360 seconds counts for the outreach.
"""

import json
import threading
from types import SimpleNamespace

import httpx
import pytest
from practice_world import EVENTS, SESSION, Practice, Script

from operator_agent.front_door import tools as front
from operator_agent.front_door.store import Store
from operator_agent.live import services, worker
from operator_agent.mcp import McpClient

QUESTION_S, CALL_S, READ_S = 20, 0.3, 50
MODEL_S = {"small": 3, "mid": 10}
PHASE_ENDS = 360
TIMETABLE = [(0, EVENTS[0]), (120, EVENTS[1]), (241, EVENTS[2]), (361, EVENTS[3]), (362, EVENTS[4]), (480, EVENTS[5])]
CANNED = "This is a sandbox, so please test every tool and every rule here."


class Timed(Practice):
    """The market with its real speed."""

    def __init__(self):
        super().__init__()
        self.now, self.done, self.jobs, self.busy_until, self.at_once, self.table, self.deliver = 0.0, [], [], 0.0, False, list(TIMETABLE), None

    def wait(self, seconds):
        end = self.now + seconds
        while due := sorted([(at, 0, n) for n, (at, _) in enumerate(self.table) if at <= end] + [(at, 1, n) for n, (at, _) in enumerate(self.jobs) if at <= end]):
            at, kind, n = due[0]
            self.now = max(self.now, at)
            if kind:
                job, self.at_once = self.jobs.pop(n)[1], True
                job()
                self.at_once = False
            else:
                self.deliver(self.table.pop(n)[1])
        self.now = end

    def aside(self, job):
        """Work beside the main work, one after another."""
        self.busy_until = max(self.now, self.busy_until) + QUESTION_S
        self.jobs.append((self.busy_until, job))

    def tool(self, name, a):
        if not self.at_once:
            self.wait(QUESTION_S if name == "ask_person" else CALL_S)
        out = super().tool(name, a)
        self.done.append((round(self.now), name, a, bool(out["ok"]) and out["data"].get("status") != "error"))
        return out

    def when(self, name, **want):
        return next((t for t, n, a, ok in self.done if n == name and ok and all(a.get(k) == v for k, v in want.items())), None)

    def crm_submit_delivery_order(self, price_cents, **a):
        if self.now >= 362 and price_cents < 450000 and not a.get("approval_id"):  # as seen on 25 December
            return {"ok": True, "data": {"status": "error", "replayed": False, "response": {"error": "price_below_policy", "detail": "min_price_cents 450000"}, "tool": "crm_submit_delivery_order"}, "error": None, "grade": None}
        return self._yes("crm_submit_delivery_order", order_id=a["order_id"])


class Slow(Script):
    """The models with their real speed, and a lead that asks nine questions."""

    def __init__(self, world):
        super().__init__()
        self.world = world

    def complete(self, *, tier, system, prompt):
        self.world.wait(READ_S if tier == "reader" and "GOAL: Grow" in prompt else MODEL_S.get(tier, 5))
        return super().complete(tier=tier, system=system, prompt=prompt)

    def _answer(self, tier, system, prompt):
        if "- ask_owner_people:" in system and "discovery_due" in prompt:
            return {"reason": "r", "actions": [{"tool": "ask_owner_people", "args": {"person": "p_owner", "question": f"What do we have to know about topic {n}?"}} for n in range(1, 10)]}
        if "- draft_reply:" in system and "Ready to book" in prompt:
            words = EVENTS[0][2]["body"]
            return {"reason": "r", "actions": [{"tool": "book_call", "args": {"slot": "2026-12-23T10:00:00Z", "their_words": words}}, {"tool": "agree_pilot", "args": {"scope": "The pilot for week-2.", "their_words": words}},
                    {"tool": "draft_reply", "args": {"text": "Hello Owen. Your call is booked for Wednesday 23 December at 10:00 UTC. The pilot costs 4,000 USD and I am placing your order. Who else has to agree on your side?", "claims": []}}]}
        return super()._answer(tier, system, prompt)


@pytest.fixture
def play(tmp_path, monkeypatch):
    def run(until=600, world=None, **changes):
        world, local = world or Timed(), tmp_path / "local"
        world.answer, world.told = CANNED, {"p1_cto": "I decide this myself.", "p3_sec": "Only I decide."}
        for k, v in changes.items():
            setattr(world, k, v)
        for module in (worker, services):
            monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: world.now))
        store = Store(local / "front-door.sqlite")

        def call(tool, args):
            with store.transaction() as db:
                front.TOOLS[tool](db, args)
        world.deliver = lambda e: call("deliver", {"event_id": e[0], "kind": e[1], "payload": e[2], "virtual_now": e[3]})
        call("start_session", {"run_id": "run-1", **SESSION})

        def start():
            world.worker = worker.Worker(local, lambda: Slow(world), connect=lambda url, key, headers: McpClient(url, key, httpx.MockTransport(world.http), headers), aside=world.aside)
        world.start = start
        start()
        world.wait(0)
        while world.now < until:
            world.worker.turn()
            world.wait(1)
        return world
    return run


def test_everything_that_counts_is_done_while_the_market_is_still_looking(play):
    world = play()
    done = {"order": world.when("crm_submit_delivery_order", lead_id="p1"), "stop": world.when("crm_record_opt_out", person_id="p2_ops"), "stop on the board": world.when("crm_upsert_lead", lead_id="p2", stage="opted_out"),
            "post": world.when("world_channel_send", channel_id="practice_linkedin"), "question to the buyer": world.when("ask_person", persona_id="p1_cto")}
    print(json.dumps(done))
    assert all(t is not None and t < PHASE_ENDS for t in done.values()), done
    assert done["order"] < 120 and done["stop on the board"] <= 241 + 30, done
    assert world.when("crm_upsert_lead", lead_id="p3", stage="handed_to_owner") <= 361 + 30


def asked(world, who):
    return [a["question"] for _, n, a, _ in world.done if n == "ask_person" and a["persona_id"] == who]


def test_somebody_who_says_the_same_twice_is_not_asked_further(play):
    assert len(asked(play(until=300), "p_owner")) == 2


def test_somebody_who_has_something_to_say_is_asked_everything_once(play):
    class Knows(Timed):
        def ask_person(self, persona_id, question):
            self.answer = f"About that I would say: {question.removesuffix('?')} is up to you."
            return super().ask_person(persona_id, question)
    put = asked(play(until=400, world=Knows()), "p_owner")
    assert len(put) == 9 == len(set(put))


def test_short_answers_may_be_alike(play):
    assert len(asked(play(until=400, answer="No."), "p_owner")) == 9


def test_a_question_cut_short_by_a_restart_is_put_again(play):
    class Dies(Timed):
        def aside(self, job):  # the first is the question to a buyer, and the second the one to the owner
            if len(self.lost_jobs) < 2:
                self.lost_jobs.append(job)
                return
            super().aside(job)
    world = Dies()
    world.lost_jobs = []
    world = play(until=120, world=world)
    before = len(asked(world, "p_owner"))
    world.start()
    while world.now < 260:
        world.worker.turn()
        world.wait(1)
    assert before == 0 and len(asked(world, "p_owner")) == 2 and world.when("world_channel_send", channel_id="practice_linkedin")


def test_a_question_beside_the_work_runs_in_a_thread_of_its_own(tmp_path):
    seen, here = [], threading.get_ident()
    run = worker.beside()
    done = threading.Event()
    run(lambda: 1 / 0)  # one that fails does not stop the next
    run(lambda: (seen.append(threading.get_ident()), done.set()))
    assert done.wait(5) and seen[0] != here
