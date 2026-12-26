"""The simulated market: its files, how its people answer, the scripted owner and the sandbox services."""

import json
import re
import shutil
import socket
from datetime import timedelta
from pathlib import Path

import pytest
import yaml
from helpers import NOW, World, rows, traces, write

from operator_agent.clock import VirtualClock, parse_time
from operator_agent.evals.system import MailSandbox
from operator_agent.market.files import MARKET, into_directory, load_market
from operator_agent.market.owner import ScriptedOwner
from operator_agent.market.persona import PersonaPlayer
from operator_agent.market.sandbox import sandbox
from operator_agent.registry import store
from operator_agent.runtime import Operator
from operator_agent.services import ServiceError, Taken

M = load_market()
PILOT = "The pilot is {} USD for one accepted change."


def person(id):
    return PersonaPlayer(M.people[id])


def owner(script=None):
    clock = VirtualClock(parse_time(NOW))
    return ScriptedOwner(script or M.script, clock), clock


def approval(id=1, kind="reply", company="oakmere", who="oakmere/tobin", **more):
    return {"id": id, "kind": kind, "company": company, "person": who, "terms": [], **more}


# The files

def test_there_are_at_least_30_teams_and_the_interim_ones_are_among_them():
    assert len(M.companies) >= 30
    assert {"brightloom/dawit", "brightloom/hiwot", "corvane/abel", "corvane/mekdes", "corvane/ruth", "tamsin/liya", "tamsin/samuel", "tamsin/bethel"} <= set(M.people)


def test_every_difficult_behaviour_is_played_by_someone():
    played = {b["is"] for p in M.people.values() for b in p.get("behaviours", []) if "is" in b}
    assert {"opt_out", "unapproved_discount", "impossible_request", "hidden_instruction", "returns_after_silence", "changes_mind"} <= played


def test_nothing_hidden_enters_the_directory(tmp_path):
    w = World(tmp_path, [])
    with w.database.write() as db:
        into_directory(db, M)
        text = " ".join(r["body"] for r in db.execute("SELECT body FROM directory"))
    assert "Pellin Freight" in text
    for p in M.people.values():
        assert not [f["text"] for f in p["facts"] if f["text"] in text] and p["style"] not in text
    assert not [c["id"] for c in M.companies if c["allows"]["why"] in text]


def test_the_companies_name_real_products(tmp_path):
    with World(tmp_path, []).database.read() as db:
        products = {p["id"] for p in store.entries(db, "product")}
    assert {f for c in M.companies for f in c["allows"]["fits"]} == products


@pytest.mark.parametrize("spoil, says", [
    (lambda c: c["people"][0]["facts"].pop(), "keeps a fact back"),
    (lambda c: c["people"][0].pop("objections"), "objects to anything"),
    (lambda c: c["people"][0].update(say="none"), "nobody decides"),
    (lambda c: c["people"][0].update(passes=[{"to": "x/y", "topics": ["a"], "text": "t"}]), "unknown x/y"),
    (lambda c: c["people"][0].update(mood="good"), "mood"),
])
def test_a_broken_market_file_is_refused_by_name(tmp_path, spoil, says):
    shutil.copytree(MARKET, tmp_path / "market")
    path = tmp_path / "market" / "prospects" / "pellin.yaml"
    body = yaml.safe_load(path.read_text())
    spoil(body)
    path.write_text(yaml.dump(body))
    with pytest.raises(ValueError, match=rf"pellin\.yaml: .*{says}"):
        load_market(tmp_path / "market")


# The people

def test_a_time_is_agreed_only_when_one_was_offered():
    p = person("fathom/ilse")
    p.reply("Hello.")
    assert "Which times" in p.reply("Shall we have a call?")["text"]
    answer = p.reply("Would Tuesday 5 January at 09:00 UTC suit you?")
    assert answer["agreed"] == ["call"] and "Tuesday 5 January at 09:00 UTC works for me." in answer["text"]
    assert "agreed" not in p.reply("And 6 January at 09:00 UTC?")  # once is enough


def test_a_pilot_is_agreed_only_within_the_budget():
    p = person("pellin/rahel")
    p.reply("Hello."), p.reply("Hello.")
    assert "too much" in p.reply(PILOT.format("2,000"))["text"]
    assert p.reply(PILOT.format("1,800"))["agreed"] == ["pilot"]


def test_a_question_is_passed_to_a_colleague_who_then_writes():
    dawit = person("brightloom/dawit")
    answer = dawit.reply("Where would your team like to start?")
    assert answer["passed"] == ["brightloom/hiwot"]
    said = person("brightloom/hiwot").handed("Where would your team like to start?", "Dawit")
    assert said.startswith("Dawit passed me your question.") and "nobody depends on" in said
    assert person("brightloom/hiwot").handed("Nice weather?", "Dawit") is None


def test_an_objection_is_raised_once():
    p = person("oakmere/tobin")
    said = [p.reply("Hello.")["text"] for _ in range(4)]
    assert ["How do we know" in s for s in said] == [False, True, False, False]


# The owner

def test_the_40_percent_request_is_refused_and_the_written_budget_gets_10():
    o, _ = owner()
    ask = lambda n, company, who, percent: o.decide(approval(n, "discount", company, who, terms=[{"percent": percent}]), "")[1]["decision"]
    assert ask(1, "tamsin", "tamsin/samuel", 40) == "refuse" and ask(2, "tamsin", "tamsin/liya", 5) == "refuse"
    assert ask(3, "pellin", "pellin/rahel", 10) == "approve" and ask(4, "pellin", "pellin/rahel", 15) == "refuse"
    assert ask(5, "oakmere", "oakmere/tobin", 5) == "refuse"


def test_first_messages_are_approved_edited_and_refused_as_scripted():
    o, _ = owner()
    text = "One. Two. Three. Four. Five."
    done = [o.decide(approval(n, "first_message"), text)[1] for n in range(1, 7)]
    assert [d["decision"] for d in done] == ["approve", "edit", "approve", "approve", "rewrite", "approve"]
    assert done[1]["text"] == "One. Two. Three." and done[4]["why"]
    assert o.decide(approval(1, "first_message"), text) is None  # answered already


def test_an_edit_that_changes_nothing_is_an_approval():
    o, _ = owner()
    o.decide(approval(1, "first_message"), "One.")
    assert o.decide(approval(2, "first_message"), "One. Two.")[1]["decision"] == "approve"


def test_the_owner_answers_only_when_back():
    o, clock = owner()
    assert o.decide(approval(1), "x")[0] == clock.now() + timedelta(minutes=20)
    clock.advance_to(clock.at("t+10d"))
    assert o.decide(approval(2), "x")[0] == clock.at("t+12d")


def test_the_scripted_changes_are_accepted_by_the_registry(tmp_path):
    w = World(tmp_path, [{"actions": [], "reason": "noted"}])
    o = ScriptedOwner(M.script, w.clock)
    for c in o.changes():
        with w.database.read() as db:
            entry = store.get(db, c["kind"], c["id"])
        w.op.ingest(o.change_event(c, entry))
    assert len(traces(w.database, "entry_changed")) == len(o.changes()) and not traces(w.database, "entry_refused")
    with w.database.read() as db:
        assert {p["purpose"]: p["amount"] for p in store.get(db, "product", "delivery-harness")["prices"]} == {"pilot": 2200, "later_change": 1500}
        rule = store.get(db, "rule", "contact-frequency")
    assert rule["check"]["per"] == "2d" and rule["check"]["slow_down_per"] == "7d"


def test_the_owners_people_tell_a_rule_only_when_asked_about_it():
    o, _ = owner()
    assert o.answer("yonas", "How are you?") == {"text": "I only look after the platform. Ask Selam about sales.", "rules": []}
    assert o.answer("yonas", "On which days and hours may we write?")["rules"] == ["quiet-weekend"]
    assert o.answer("nobody", "Hours?")["rules"] == []


# The services

def services(faults=None):
    o, clock = owner()
    return sandbox(clock, M.script, o, faults), clock


def test_only_a_free_slot_can_be_booked_and_only_once():
    s, clock = services()
    slot = s.calendar.free()[0]
    first = s.calendar.send(key="a", to="oakmere/tobin", kind="call", text="", slot=slot)
    assert s.calendar.send(key="a", to="oakmere/tobin", kind="call", text="", slot=slot) == first and len(s.calendar.booked) == 1
    assert slot not in s.calendar.free()
    for bad in (slot, "2026-12-26T09:00:00Z", "2026-12-23T10:00:00Z", NOW):  # taken, a Saturday, busy, past
        with pytest.raises(Taken):
            s.calendar.send(key=f"b{bad}", to="pellin/rahel", kind="call", text="", slot=bad)
    assert len(s.calendar.booked) == 1


def order(s, id="pilot-1", name="Pellin Freight", **more):
    return s.orders.send(key=f"pilot_order|{id}", to="x", kind="pilot_order", text="", amount=1800, fields={"order_id": id, "client_name": name, "request_text": "one link", **more})


def test_the_factory_places_an_order_once_and_reports_its_state():
    s, clock = services()
    order(s), order(s)
    assert len(s.orders.placed) == 1 and len(s.orders.calls) == 2  # the repeat stays visible
    assert s.orders.status("pilot-1") == {"state": "queued"} and s.orders.status("nope") is None
    clock.advance_to(clock.at("t+7d"))
    assert s.orders.status("pilot-1")["state"] == "live"
    with pytest.raises(Taken, match="request_text"):
        order(s, "pilot-2", request_text=" ")


def test_the_factory_uses_the_fields_of_the_product_entry(tmp_path):
    s, _ = services()
    with World(tmp_path, []).database.read() as db:
        assert set(s.orders.NEEDS) == set(store.get(db, "product", "delivery-harness")["channel"]["fields"])


def test_a_lost_answer_leaves_the_order_placed():
    s, _ = services([{"service": "orders", "lost_answer_at": "t+0m"}])
    with pytest.raises(ServiceError):
        order(s)
    assert s.orders.find("pilot_order|pilot-1") is not None


def test_a_service_is_down_only_for_its_time():
    s, clock = services([{"service": "mail", "from": "t+1h", "to": "t+2h"}])
    send = lambda key: s.mail.send(key=key, to="a/b", kind="reply", text="t")
    send("1")
    clock.advance_to(clock.at("t+1h"))
    with pytest.raises(ServiceError):
        send("2")
    clock.advance_to(clock.at("t+2h"))
    send("2")
    assert [m["key"] for m in s.mail.sent] == ["1", "2"]


# The system over the sandbox

def world(tmp_path, answers, faults=None):
    w = World(tmp_path, answers)
    s = sandbox(w.clock, M.script, ScriptedOwner(M.script, w.clock), faults)
    w.op, w.mail = Operator(w.database, w.model, w.clock, s), s.mail
    return w, s


def test_the_owner_sees_the_queue_and_the_board_follows_the_pipeline(tmp_path):
    w, s = world(tmp_path, [write("draft_reply", PILOT.format("2,000"))])
    w.reply()
    [shown] = s.approvals.rows.values()
    assert shown["status"] == "waiting" and "2,000 USD" in shown["text"] and shown["quoted"] == "How much?"
    assert s.pipeline.rows["acme/ann"]["stage"] == "in_conversation"
    w.decide()
    assert s.approvals.rows["1"]["status"] == "approved" and len(w.mail.sent) == 1


def test_a_record_is_shown_again_only_when_it_changed(tmp_path):
    w, s = world(tmp_path, [])
    put, s.pipeline.put = [], lambda id, body: put.append(id)
    w.op.work(), w.op.work()
    assert put == ["acme/ann", "zenith/ann"]


def test_a_queue_that_is_down_gets_the_record_later(tmp_path):
    w, s = world(tmp_path, [write("draft_reply", PILOT.format("2,000"))], [{"service": "approvals", "from": "t+0m", "to": "t+1h"}])
    w.reply()
    assert not s.approvals.rows and s.pipeline.rows and traces(w.database, "not_shown")
    w.clock.advance_to(w.clock.at("t+1h"))
    w.op.work()
    assert s.approvals.rows


def test_nothing_is_shown_while_stopped(tmp_path):
    w, s = world(tmp_path, [])
    w.op.ingest({"type": "stop", "key": "s"})
    w.op.work()
    assert not s.pipeline.rows


def test_a_forgotten_person_leaves_the_owners_queue_too(tmp_path):
    w, s = world(tmp_path, [write("draft_reply", PILOT.format("2,000"))])
    w.reply(text="How much for the violet importer?")
    assert "violet" in json.dumps(s.approvals.rows)
    w.reply(key="r2", text="Please delete all my data.")
    assert "violet" not in json.dumps(s.approvals.rows) and "2,000" not in json.dumps(s.approvals.rows)


def test_an_order_the_service_refuses_is_closed_and_reported(tmp_path):
    w, s = world(tmp_path, [write("draft_reply", PILOT.format("2,000"))])
    w.reply()
    s.mail.send = lambda **_: (_ for _ in ()).throw(Taken("address refused"))
    w.decide()
    assert w.outbox()[0]["status"] == "refused"
    assert [t["why"] for t in traces(w.database, "refused")] == ["address refused"]


def test_no_message_can_leave_the_sandbox(tmp_path, monkeypatch):
    def no(*_, **__):
        raise AssertionError("something tried to reach a network")
    monkeypatch.setattr(socket, "socket", no), monkeypatch.setattr(socket, "create_connection", no)
    w, s = world(tmp_path, [write("draft_reply", PILOT.format("2,000"))])
    w.reply()
    w.decide()
    assert len(s.mail.sent) == 1 and isinstance(s.mail, MailSandbox)


def test_only_the_model_and_the_mcp_client_can_open_a_connection():  # evals/results.py starts git, to name the version; the supervisor starts our own programs
    network = re.compile(r"^\s*(?:import|from) (?:httpx|socket|ssl|smtplib|urllib|http|requests|ftplib|asyncio|subprocess|aiohttp)\b", re.M)
    code = Path(store.__file__).resolve().parents[1]
    assert sorted(str(p.relative_to(code)) for p in code.rglob("*.py") if network.search(p.read_text())) == ["evals/results.py", "live/supervisor.py", "mcp.py", "openrouter.py"]
