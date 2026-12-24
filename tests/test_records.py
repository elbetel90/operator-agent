"""Promises, expiry, forgetting, summaries, budgets and what the traces hold."""

import json

from helpers import LEAD, NOW, World, rows, system, traces, write

from operator_agent import leases, memory
from operator_agent.clock import parse_duration, parse_time
from operator_agent.front_door.capture import Capture
from operator_agent.front_door.forget import clean
from operator_agent.front_door.store import Store
from operator_agent.front_door.tools import deliver
from operator_agent.registry import store as registry

ANN = "acme/ann"
ASK = "Which systems are in your backlog?"
PLAN = "I will send you a plan on Friday."
DUE = [{"what": "send the plan", "due": "2026-12-25T12:00:00Z"}]


def promises(w):
    return rows(w.database, "SELECT status, due_at FROM memory WHERE kind = 'commitment'")


def test_a_promise_is_open_only_once_its_message_is_sent(tmp_path):
    w = World(tmp_path, [write("draft_reply", PLAN, commitments=DUE), write("draft_reply", PLAN + " Again.", commitments=DUE)])
    w.reply()
    assert [p["status"] for p in promises(w)] == ["pending"] and w.waiting()[0]["status"] == "waiting"
    w.decide()
    assert promises(w) == [{"status": "active", "due_at": DUE[0]["due"]}]
    w.reply("r2")
    w.decide("refuse")
    assert [p["status"] for p in promises(w)] == ["active", "never_sent"]


def test_a_promise_without_a_commitment_goes_back(tmp_path):
    w = World(tmp_path, [write("draft_reply", PLAN), write("draft_reply", ASK)])
    w.reply()
    assert "needs a commitment" in w.model.seen[1]["prompt"]


def test_an_open_promise_stays_in_view_after_a_summary_and_can_be_closed(tmp_path):
    w = World(tmp_path, [
        write("draft_reply", PLAN, commitments=DUE),
        {"reason": "r", "actions": [], "memory_writes": [{"kind": "summary", "scope": "prospect", "text": "We talked."}]},
        {"reason": "r", "actions": [{"tool": "close_commitment", "args": {"id": 1, "how": "done"}}]}])
    w.reply()
    w.decide()
    w.reply("r2")
    w.reply("r3")
    assert "send the plan" in w.model.seen[2]["prompt"]
    assert promises(w)[0]["status"] == "done"


def test_an_unanswered_question_expires_and_is_never_a_yes(tmp_path):
    w = World(tmp_path, [write("draft_reply", ASK)])
    w.reply()
    [a] = w.waiting()
    for hour, open_ in ((47, 1), (48, 1), (95, 1), (96, 0)):  # the owner may have been away, so it is asked twice
        w.clock.advance_to(w.clock.at(f"t+{hour}h"))
        w.op.ingest({"type": "heartbeat", "key": f"h{hour}"})
        w.op.work()
        assert len(w.waiting()) == open_
    assert len(traces(w.database, "asked_again")) == 1
    assert [t["guard"] for t in traces(w.database, "refused")] == ["expired"] and traces(w.database, "refused")[0]["tell"]
    w.op.ingest({"type": "owner_decision", "approval": a["id"], "decision": "approve", "channel": "console", "key": "late"})
    w.op.work()
    assert w.texts() == []


def test_a_stale_lease_is_released_and_reported(tmp_path):
    w = World(tmp_path, [])
    with w.database.write() as db:
        assert leases.acquire(db, "acme", "dead worker", parse_time(NOW), parse_duration("10m"))
    w.clock.advance_to(w.clock.at("t+1h"))
    w.op.ingest({"type": "heartbeat", "key": "h"})
    assert "leases_released" in traces(w.database, "heartbeat")[0]["result"]
    assert rows(w.database, "SELECT * FROM leases") == []


def test_a_summary_lists_the_messages_its_writer_has_read(tmp_path):
    note = {"reason": "r", "actions": [], "memory_writes": [{"kind": "summary", "scope": "prospect", "text": "s"}]}
    w = World(tmp_path, [note, note])
    for key in ("r1", "r2"):
        w.reply(key)
    first, second = rows(w.database, "SELECT * FROM memory WHERE kind = 'summary' ORDER BY id")
    ids = [m["id"] for m in rows(w.database, "SELECT id FROM messages ORDER BY rowid")]
    assert json.loads(first["covers"]) == ids[:1] and set(json.loads(second["covers"])) == set(ids)
    assert first["replaced_by"] == second["id"] and second["source"].startswith("trace:") and second["at"]


MARK = "zebra-pancake"


def everything(w):
    """Every stored value, whatever its table."""
    names = [r["name"] for r in rows(w.database, "SELECT name FROM sqlite_master WHERE type = 'table'")]
    return json.dumps({n: rows(w.database, f"SELECT * FROM {n}") for n in names})


def test_forgetting_leaves_no_word_of_theirs_anywhere(tmp_path):
    w = World(tmp_path, [
        {**write("draft_reply", f"Which systems are in the {MARK} backlog?"), "reason": f"asked about {MARK}",
         "memory_writes": [{"kind": "fact", "scope": "prospect", "text": f"likes {MARK}"}, {"kind": "fact", "scope": "prospect", "about": "company", "text": f"builds {MARK}"}]},
        write("draft_reply", f"Who owns the {MARK} work?")])
    w.reply(text=f"We work on {MARK}.")
    w.decide()
    w.reply("r2", text=f"More about {MARK}?")
    assert MARK in everything(w)
    w.reply("r3", text=f"Please delete my data. {MARK}")
    assert MARK not in everything(w)
    assert traces(w.database, "forgotten")[0]["kept"]
    w.reply("r4", text=f"Are you there, {MARK}?")  # later words are not kept either
    assert MARK not in everything(w) and len(w.texts()) == 1 and rows(w.database, "SELECT stage FROM pipeline WHERE person = ?", ANN) == [{"stage": "opted_out"}]
    assert "zenith/ann" in everything(w)


def test_the_owner_can_have_someone_forgotten_and_nobody_else_can(tmp_path):
    w = World(tmp_path, [LEAD])
    w.reply(text=MARK)
    w.op.ingest({"type": "forget", "prospect": ANN, "channel": "mail", "key": "f1"})
    assert MARK in everything(w)
    w.op.ingest({"type": "forget", "prospect": ANN, "channel": "console", "key": "f2"})
    assert MARK not in everything(w)


def test_all_agents_together_have_a_daily_limit(tmp_path):
    run, model, clock = system(tmp_path, [LEAD] * 9, cost=0.45)
    with run.database.write() as db:
        owner = {k: v for k, v in registry.get(db, "owner", "selam").items() if k not in ("version", "ref", "effective_at", "source_ref")}
        assert registry.put(db, "owner", {**owner, "usd_per_day": 0.8}, at=NOW, source="test").ok
    for n, kind in enumerate(("reply", "follow_up_due", "new_prospect")):
        run.ingest({"type": kind, "prospect": "acme/ann", "text": "hi", "key": f"k{n}"})
        run.work()
    assert len(model.seen) == 2 and [t["whose"] for t in traces(run.database, "budget_reached")] == ["everyone"]
    clock.advance_to(clock.at("t+1d"))
    run.work()
    assert len(model.seen) == 3


def test_every_step_has_a_full_trace_and_nothing_holds_a_credential(tmp_path):
    fake = "sk-" + "or-v1-0123456789abcdef"
    w = World(tmp_path, [{**write("draft_reply", ASK), "reason": f"they sent {fake}", "memory_writes": [{"kind": "fact", "scope": "prospect", "text": f"key {fake}"}]}])
    w.reply(text=f"Our key is {fake}")
    w.decide()
    assert fake not in everything(w)
    [t] = traces(w.database, "done")
    assert t["trigger"] and t["agent"] and t["reason"] and t["usage"]["models"] and t["cost_usd"] is not None
    assert all({"source", "tokens", "refs"} <= set(c) for c in t["context"])
    assert t["actions"][0]["tool"] == "draft_reply" and t["actions"][0]["tier"] == "wait"


def test_forgetting_reaches_the_front_door_files_and_the_bytes_on_disk(tmp_path):
    local = tmp_path / "local"
    store, capture = Store(local / "front-door.sqlite"), Capture(local / "contract-capture.jsonl")

    def arrives(id, person, text):
        args = {"event_id": id, "kind": "reply", "payload": {"prospect": person, "text": text}}
        with store.transaction() as db:
            deliver(db, args)
        capture.write({"item": args})
    w = World(tmp_path, [LEAD] * 9)
    w.op.clean_outside = lambda names: clean(local, names)
    for id, person, text in (("e1", ANN, f"we use {MARK}"), ("e2", "acme/anna", "other words"), ("e3", ANN, f"Please delete my data. {MARK}")):
        w.reply(id, person, text)
        arrives(id, person, text)  # the front door can write its copy after we have acted
    w.op.ingest({"type": "heartbeat", "key": "h"})
    for file in [p for p in tmp_path.rglob("*") if p.is_file()]:
        assert MARK.encode() not in file.read_bytes(), file.name
    assert "other words" in (local / "contract-capture.jsonl").read_text()
    with store.transaction() as db:
        assert deliver(db, {"event_id": "e1"}) == {"event_id": "e1", "status": "accepted"}
        assert db.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 3
