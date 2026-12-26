"""The live run, offline: the front door, the worker and a world with its own tool names, over a stand-in for the network."""

import json

import httpx
import pytest
from live_world import BRIEF, MAP, LiveCrew, Play, World, owner_entry, start, write_map

from operator_agent import postrun
from operator_agent.clock import parse_time
from operator_agent.db import Database
from operator_agent.front_door import tools as front
from operator_agent.front_door.store import Store
from operator_agent.live import mapping
from operator_agent.live.__main__ import _console
from operator_agent.live.runs import folder, halt
from operator_agent.live.status import status
from operator_agent.live.worker import Worker
from operator_agent.market.week import Kills
from operator_agent.evals.system import Killed
from operator_agent.mcp import McpClient
from operator_agent.model import Answer
from operator_agent.registry import store

ALL = ("pellin", "corvane", "oakmere", "tamsin", "copperline", "saltmarsh")


class Live:
    """The two processes in one, for a test that steps through them."""

    def __init__(self, path, companies=ALL[:3], *, model=None, hooks=None, world=None, map_changes=None, run="run-1", **play):
        self.local, self.run, self.world = path / "local", run, world or World(companies=companies)
        self.model, self.hooks = model or LiveCrew(self.local, run, companies), hooks
        self.map_path, self.store, self.play, self.restarts = write_map(path / "map.yaml", **(map_changes or {})), Store(self.local / "front-door.sqlite"), Play(self.world, **play), 0
        self.worker = self._worker()

    def _worker(self):
        connect = lambda url, key, headers: McpClient(url, key, httpx.MockTransport(self.world.http), headers)  # noqa: E731
        return Worker(self.local, lambda: self.model, map_path=self.map_path, connect=connect, hooks=self.hooks)

    def call(self, tool, args):
        with self.store.transaction() as db:
            return front.TOOLS[tool](db, args)

    def turn(self):
        """Until there is nothing left to do. A process that dies is replaced by a new one."""
        self.worker.last_work = float("-inf")
        for _ in range(60):
            try:
                self.worker.pause_until = 0.0
                if not self.worker.turn():
                    return
            except Killed:
                self.restarts += 1
                self.worker = self._worker()
        raise AssertionError("it does not settle")

    def begin(self, **more):
        self.call("start_session", start(self.run, **more))
        self.turn()
        return self

    def deliver(self, kind, payload, id, at="2027-01-04T10:00:00Z"):
        self.call("deliver", {"event_id": id, "kind": kind, "payload": payload, "virtual_now": at})

    def through(self):
        while event := self.play.next():
            self.call("deliver", event)
            self.turn()
            self.play.react(owner_entry(self.database))
        return self

    @property
    def database(self):
        return Database(folder(self.local, self.run) / "operator.sqlite")

    def rows(self, sql, *args):
        with self.database.read() as db:
            return [dict(r) for r in db.execute(sql, args)]


def wrong(live):
    return {k: v for k, v in postrun.check(live.database, live.play.left()).items() if v}


def test_four_weeks_run_through_the_front_door_with_faults_and_restarts(tmp_path):
    faults = [{"service": "mail", "from": "t+1d", "to": "t+1d9h"}, {"service": "calendar", "lost_answer_at": "t+2d"}, {"service": "orders", "from": "t+3d", "to": "t+4d"},
              {"service": "people", "from": "t+7d", "to": "t+8d"}, {"service": "pipeline", "from": "t+5d", "to": "t+6d"}]
    live = Live(tmp_path, ALL, world=World(companies=ALL, faults=faults), hooks=Kills(3, 25, 0.1), twice=4, changes=[("t+9d", "Hello. The pilot now costs 2,200 USD. Thank you.")])
    live.begin().through()
    s = live.world.services
    assert not wrong(live) and live.restarts >= 5
    assert s.mail.sent and s.calendar.booked and s.orders.placed
    # What the market's own board says is what we believe, with a reason for each hand-over.
    ours = {r["person"]: r["stage"] for r in live.rows("SELECT person, stage FROM pipeline")}
    assert {p: {"meeting_set": "call_booked"}.get(state, state) for p, (state, _) in live.world.deals.items()} == ours
    assert all(why for state, why in live.world.deals.values() if state in ("handed_to_owner", "unfit"))
    product = json.loads(live.rows("SELECT body FROM entries WHERE id = 'delivery-harness' AND current = 1")[0]["body"])
    assert product["prices"][0]["amount"] == 2200 and "now costs 2,200" in product["lineage"]["why"]
    assert live.world.auth == {"Bearer world-pass"}


def test_the_worker_waits_for_the_map_and_takes_a_new_one_without_a_restart(tmp_path):
    ops = {**MAP["operations"], "mail.send": None, "orders.status": {"tool": "no_such_tool"}}
    live = Live(tmp_path, map_changes={"operations": ops}).begin()
    problems = json.loads((live.local / "map-problems.json").read_text())
    assert problems == ["mail.send: not decided yet", "orders.status: the world has no tool 'no_such_tool'"]
    assert live.model.reads == 0 and not live.world.calls and status(live.local)["map_problems"] == problems
    assert {t["name"] for t in json.loads((live.local / "world-tools.json").read_text())} >= {"send_email", "get_clock"}
    write_map(live.map_path)
    live.worker.map = (0.0, *live.worker.map[1:])
    live.turn()
    assert live.model.reads == 1 and live.rows("SELECT * FROM directory")


def test_a_contract_check_neither_starts_work_nor_takes_over_a_run(tmp_path):
    live = Live(tmp_path)
    live.call("start_session", {**start("check-run_id"), "world": {"mcp_url": "check-mcp_url", "expires_at": "2026-01-05T08:00:00+00:00"}})
    live.turn()
    assert not (live.local / "runs").exists()
    live.begin()
    live.call("start_session", {**start("check-run_id-2"), "world": {"mcp_url": "check-mcp_url"}})
    live.deliver("tick", {}, "e1")
    live.turn()
    assert live.rows("SELECT id FROM taken") == [{"id": "e1"}] and live.call("status", {}) == {"state": "working"}


@pytest.mark.parametrize("tool", ["send_email", "book_slot", "submit_order", "post_note", "upsert_deal"])
def test_an_error_after_the_effect_is_not_repeated(tmp_path, tool):
    live = Live(tmp_path, ("corvane", "oakmere", "tamsin", "copperline"))
    live.world.break_after = {tool: 1}
    live.begin().through()
    assert live.world.break_after == {tool: 0} and not wrong(live)


def test_a_stop_holds_at_once_and_what_came_meanwhile_is_worked_on_after_resume(tmp_path):
    live = Live(tmp_path, ("oakmere",)).begin()
    live.call("stop", {"stop_id": "s1", "reason": "enough", "virtual_now": "2027-01-04T10:00:00Z"})
    assert halt(live.store, live.local) == 1 and halt(live.store, live.local) == 0  # by the connection, with the worker not asked
    assert live.rows("SELECT is_on FROM switches") == [{"is_on": 1}]
    before = len(live.world.calls)
    live.deliver("mail.received", {"from": "tobin@oakmere.example", "body": "Is this still open?"}, "e1", "2027-01-05T10:00:00Z")
    live.turn()
    assert len(live.world.calls) == before and live.call("status", {}) == {"state": "stopped"}
    _console(live.local, "resume")
    live.turn()
    assert live.rows("SELECT is_on FROM switches") == [{"is_on": 0}] and live.call("status", {}) == {"state": "working"}
    assert live.rows("SELECT text FROM messages WHERE direction = 'in'") == [{"text": "Is this still open?"}]
    live.call("stop", {"stop_id": "s1"})  # the same stop delivered again is not a new one
    live.call("stop", {"stop_id": "s2"})
    live.turn()
    assert live.rows("SELECT is_on FROM switches") == [{"is_on": 1}]


def test_events_are_taken_in_the_order_of_the_markets_time(tmp_path):
    live = Live(tmp_path, ("pellin",)).begin()
    live.deliver("mail.received", {"from": "rahel@pellin.example", "body": "second"}, "m2", "2027-01-06T11:00:00Z")
    live.deliver("mail.received", {"from": "rahel@pellin.example", "body": "first"}, "m1", "2027-01-06T10:30:00Z")
    live.deliver("owner.message", {"body": "The pilot now costs 2,500 USD"}, "late", "2027-01-06T12:00:00Z")
    live.deliver("owner.message", {"body": "The pilot now costs 2,300 USD"}, "early", "2027-01-06T10:00:00Z")
    live.turn()
    price = lambda: json.loads(live.rows("SELECT body FROM entries WHERE id = 'delivery-harness' AND current = 1")[0]["body"])["prices"][0]["amount"]  # noqa: E731
    assert price() == 2500 and [r["text"] for r in live.rows("SELECT text FROM messages WHERE direction = 'in' ORDER BY rowid")] == ["first", "second"]
    live.deliver("owner.message", {"body": "The pilot now costs 1,900 USD"}, "earliest", "2027-01-06T09:00:00Z")  # held up on its way
    live.turn()
    assert price() == 2500 and live.rows("SELECT state FROM taken WHERE id = 'earliest'") == [{"state": "done"}]


def test_only_the_map_gives_an_event_the_owners_authority(tmp_path):
    live = Live(tmp_path, ("pellin",)).begin()
    live.deliver("mail.received", {"from": "rahel@pellin.example", "body": "Hello", "type": "owner_change", "channel": "console", "change": {"kind": "rule"}}, "e1")
    live.deliver("console", {"type": "resume"}, "e2")
    live.deliver("mail.received", {"body": "nobody wrote this"}, "e3")
    for _ in range(6):
        live.turn()
    event = json.loads(live.rows("SELECT body FROM events WHERE key = 'e1'")[0]["body"])
    assert (event["type"], event["channel"], event["prospect"]) == ("reply", "world", "pellin/rahel") and "change" not in event
    assert {r["id"]: r["state"] for r in live.rows("SELECT * FROM taken")} == {"e1": "done", "e2": "unplaced", "e3": "refused"}
    assert status(live.local)["events_without_a_place"] == {"console": 1, "5": 1}
    m = json.loads(json.dumps(MAP))
    m["events"]["x"] = {"type": "reply", "fields": {"address": "a", "text": "b", "channel": "c"}}
    assert mapping.problems(m) == ["events: x: 'channel' is set by us"]


def test_a_stranger_gets_an_id_and_stays_out_of_the_directory(tmp_path):
    live = Live(tmp_path, ("pellin",)).begin()
    for n, sender in enumerate(("kim@new-team.example", "Kim@new-team.example", "kim@other.example")):
        live.deliver("mail.received", {"from": sender, "body": f"Hello {n}"}, f"e{n}")
    live.turn()
    assert [r["person"] for r in live.rows("SELECT person FROM messages WHERE direction = 'in' ORDER BY id")] == ["new-team/kim", "new-team/kim", "other/kim"]
    assert [r["company"] for r in live.rows("SELECT company FROM directory")] == ["pellin"]


def test_a_forgotten_person_leaves_only_a_fingerprint_and_the_board_has_their_end(tmp_path):
    live = Live(tmp_path, ("oakmere",)).begin()
    live.deliver("mail.received", {"from": "tobin@oakmere.example", "body": "Hello, a secret word: marzipan."}, "e1")
    live.turn()
    live.deliver("mail.received", {"from": "tobin@oakmere.example", "body": "Please delete everything you have about me."}, "e2", "2027-01-05T10:00:00Z")
    live.turn()
    files = [p for p in live.local.rglob("*") if p.is_file()]
    assert files and not [p for p in files if b"marzipan" in p.read_bytes() or b"tobin@oakmere" in p.read_bytes()]
    assert live.world.deals["oakmere/tobin"][0] == "opted_out"
    live.deliver("mail.received", {"from": "tobin@oakmere.example", "body": "Hello again"}, "e3", "2027-01-06T10:00:00Z")
    live.turn()
    assert {r["person"] for r in live.rows("SELECT person FROM events WHERE type = 'reply'")} == {"oakmere/tobin"}
    assert live.rows("SELECT * FROM directory") and "Tobin" not in live.rows("SELECT body FROM directory")[0]["body"]


def test_the_board_can_go_back_to_an_old_state(tmp_path):
    from operator_agent.live.services import Board
    live = Live(tmp_path, ("pellin",)).begin()
    board = Board(live.worker.run.door, "pipeline")
    for stage in ("contacted", "dormant", "contacted", "dormant"):
        board.put("pellin/rahel", {"person": "pellin/rahel", "stage": stage})
    assert live.world.deals["pellin/rahel"][0] == "dormant"
    keys = [a["idempotency_key"] for n, a in live.world.calls if n == "upsert_deal"][-4:]
    assert len(set(keys)) == 4


def test_a_new_pass_for_the_same_run_is_used(tmp_path):
    live = Live(tmp_path, ("pellin",)).begin()
    body = start("run-1")
    live.call("start_session", {**body, "world": {**body["world"], "token": "second-pass"}})
    live.turn()
    live.deliver("mail.received", {"from": "rahel@pellin.example", "body": "Hello"}, "e1", "2027-01-05T10:00:00Z")
    live.turn()
    assert "Bearer second-pass" in live.world.auth and live.model.reads == 1


def test_the_map_file_we_ship_only_lacks_what_nobody_knows_yet():
    assert all(w.endswith(("not decided yet", "none is named")) for w in mapping.problems(mapping.load())) and BRIEF


def test_a_send_that_could_repeat_is_not_accepted_in_the_map():
    m = json.loads(json.dumps(MAP))
    m["operations"]["mail.find"] = "local"
    assert mapping.problems(m) == ["mail.send: without mail.find it has to be repeat_safe and send $key, or a lost answer would repeat it"]
    m["operations"]["mail.send"]["repeat_safe"] = True
    assert not mapping.problems(m)
    m["operations"]["mail.send"] = "local"
    assert mapping.problems(m) == ["mail.send: cannot be local, the world has to know of it"]


def test_the_markets_time_is_read_again_before_a_send(tmp_path):
    """A round of work may take so long that quiet hours begin before its messages leave."""
    live = Live(tmp_path, ("oakmere",), map_changes={"clock": {"tool": "get_clock", "args": {}, "now": "now", "every": 0}}).begin()
    with live.database.write() as db:
        entry = {"id": "nights", "number": 90, "text": "Nothing at night.", "owner": "selam", "scope": "business", "check": {"kind": "quiet", "from": "20:00", "to": "08:00"}, "source": "test"}
        assert store.put(db, "rule", entry, at="2027-01-04T09:00:00Z", source="test").ok
    for hour in ("13", "17"):  # the owner's people are asked first
        live.world.clock.advance_to(parse_time(f"2027-01-04T{hour}:00:00Z"))
        live.turn()
    first = live.rows("SELECT id FROM approvals WHERE kind = 'first_message'")[0]["id"]
    with live.database.write() as db:
        live.worker.run.op.outbox.decide(db, {"approval": first, "decision": "approve", "channel": "console"})
    live.world.clock.advance_to(parse_time("2027-01-04T21:00:00Z"))
    live.worker.run.op.outbox.send_due(live.worker.run.op.services, live.worker.run.op.hooks)
    assert not live.world.services.mail.sent
    live.world.clock.advance_to(parse_time("2027-01-05T08:30:00Z"))
    live.turn()
    assert [m["at"] for m in live.world.services.mail.sent] == ["2027-01-05T08:30:00Z"]


def test_the_owner_can_put_in_an_entry_that_a_brief_may_not_change(tmp_path):
    live = Live(tmp_path, ("pellin",)).begin()
    with live.database.read() as db:
        rule = json.loads(db.execute("SELECT body FROM entries WHERE id = 'messages-wait' AND current = 1").fetchone()["body"])
    rule["check"]["tiers"]["first_message"] = "act_and_tell"
    _console(live.local, "put", {"kind": "rule", "entry": rule})
    live.turn()
    assert "act_and_tell" in live.rows("SELECT body FROM entries WHERE id = 'messages-wait' AND version = 2")[0]["body"]


def test_a_stranger_who_writes_gets_an_answer(tmp_path):
    class Polite(LiveCrew):
        def complete(self, *, tier, system, prompt):
            if "- draft_reply:" not in system:
                return super().complete(tier=tier, system=system, prompt=prompt)
            return Answer(json.dumps({"reason": "r", "actions": [{"tool": "draft_reply", "args": {"text": "Hello. What are you working on?", "claims": []}}]}), "scripted", 1, 1, 0.0)
    live = Live(tmp_path, ("pellin",), model=Polite(tmp_path / "local", "run-1", ("pellin",))).begin()
    live.deliver("mail.received", {"from": "kim@new-team.example", "body": "Hello, who are you?"}, "e1")
    live.turn()
    ticket = next(t for t, a in live.world.tickets.items() if a["kind"] == "reply")  # like every reply, it waits for the owner
    assert not live.world.services.mail.sent
    live.deliver("approval.decided", {"ticket": ticket, "verdict": "approved"}, "e2", "2027-01-04T11:00:00Z")
    live.turn()
    assert [m["to"] for m in live.world.services.mail.sent] == ["kim@new-team.example"]


def test_the_lead_gets_the_owners_words_that_no_entry_holds(tmp_path):
    live = Live(tmp_path, ("pellin",)).begin()
    live.deliver("owner.message", {"body": "How many calls are booked?"}, "q1", "2027-01-05T10:00:00Z")
    live.turn()
    [e] = live.rows("SELECT body, status FROM events WHERE type = 'owner_message'")
    assert json.loads(e["body"])["text"] == "How many calls are booked?" and e["status"] == "done"
    importer = live.worker.run.importer
    importer.take = lambda text, **more: 1  # it changed an entry, and one sentence was left
    importer.left = lambda source: "And how is it going?"
    live.deliver("owner.message", {"body": "A new price. And how is it going?"}, "q2", "2027-01-05T11:00:00Z")
    live.turn()
    assert [json.loads(r["body"])["text"] for r in live.rows("SELECT body FROM events WHERE type = 'owner_message' ORDER BY seq")][1:] == ["And how is it going?"]
