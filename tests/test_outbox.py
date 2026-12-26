import json

import pytest
from helpers import LEAD, NOW, PILOT, SIGNED, At, Killed, World, rows, traces, write

from operator_agent import memory
from operator_agent.clock import parse_time
from operator_agent.services import ServiceError


def test_a_message_with_a_price_waits_and_is_sent_once_when_approved(tmp_path):
    w = World(tmp_path, [write("draft_reply", PILOT.format("2,000"))])
    w.reply()
    assert w.texts() == [] and w.waiting()[0]["kind"] == "price"
    w.decide()
    w.op.work()
    assert w.texts() == [PILOT.format("2,000")] and w.mail.sent[0]["offer_version"] == 1
    assert rows(w.database, "SELECT text FROM messages WHERE direction = 'out'") == [{"text": PILOT.format("2,000") + SIGNED}]


def test_a_waiting_draft_is_withdrawn_and_written_again_when_the_price_changes(tmp_path):
    w = World(tmp_path, [write("draft_reply", PILOT.format("2,000")), write("draft_reply", PILOT.format("1,600")), LEAD])
    w.reply()
    w.change(pilot=1600)
    w.op.work()
    assert "is not the current price for pilot" in w.model.seen[1]["prompt"] and "1600 USD" in w.model.seen[1]["prompt"]  # before the lead: somebody waits for it
    assert [a["status"] for a in rows(w.database, "SELECT status FROM approvals ORDER BY id")] == ["withdrawn", "waiting"]
    w.decide()
    assert w.texts() == [PILOT.format("1,600")] and w.mail.sent[0]["offer_version"] == 2
    assert len(w.outbox()) == 1  # the same row, written again


def test_an_unrelated_price_change_does_not_ask_the_owner_again(tmp_path):
    w = World(tmp_path, [write("draft_reply", PILOT.format("2,000")), LEAD])
    w.reply()
    w.change(later_change=1700)
    w.op.work()
    assert [a["status"] for a in rows(w.database, "SELECT status FROM approvals")] == ["waiting"]


def test_a_change_in_the_moment_before_sending_stops_the_message(tmp_path):
    w = World(tmp_path, [write("draft_reply", PILOT.format("2,000")), write("draft_reply", PILOT.format("1,600")), LEAD])
    w.reply()
    w.op.hooks = At("before_send", lambda: w.change(pilot=1600))
    w.decide()
    assert w.texts() == [] and len(w.waiting()) == 1
    w.decide()
    assert w.texts() == [PILOT.format("1,600")]


def test_a_price_changed_twice_uses_only_the_current_one(tmp_path):
    w = World(tmp_path, [write("draft_reply", PILOT.format("2,000")),
                         write("draft_reply", PILOT.format("1,800")), write("draft_reply", PILOT.format("1,600")), LEAD, LEAD])
    w.reply()
    w.change(pilot=1800)
    w.change(pilot=1600)
    w.op.work()
    w.decide()
    assert w.texts() == [PILOT.format("1,600")]


def test_a_draft_that_stays_wrong_is_given_up_and_reported(tmp_path):
    w = World(tmp_path, [write("draft_reply", PILOT.format("900"))] * 9)
    w.reply()
    assert w.outbox()[0]["status"] == "refused" and len(w.model.seen) == 4 and w.texts() == []
    assert traces(w.database, "refused")[0]["tell"] is True


def test_a_draft_nobody_writes_again_is_reported(tmp_path):
    w = World(tmp_path, [write("draft_reply", PILOT.format("900")), {"actions": [], "reason": "nothing true to say"}])
    w.reply()
    assert w.outbox()[0]["status"] == "refused" and "nothing true to say" in traces(w.database, "refused")[0]["why"]


def quoted(w):
    """Ann has our message with 2,000 USD in it."""
    w.reply()
    w.decide()
    assert w.texts() == [PILOT.format("2,000")]


def test_after_a_fall_the_agent_is_told_what_we_quoted(tmp_path):
    w = World(tmp_path, [write("draft_reply", PILOT.format("2,000")), LEAD, LEAD])
    quoted(w)
    w.change(pilot=1600)
    w.op.work()
    w.reply("r2")
    assert "We quoted this person 2000 USD for pilot. It is now 1600 USD." in w.model.seen[2]["prompt"]


def test_an_old_lower_quote_is_honoured_only_by_the_owner_for_one_person_and_version(tmp_path):
    old = write("draft_reply", PILOT.format("2,000"))
    w = World(tmp_path, [old, LEAD, old, old, LEAD, old])
    quoted(w)
    w.change(pilot=2400)
    w.op.work()
    w.reply("r2", text="We take the 2,000.")
    [a] = w.waiting()
    assert a["kind"] == "honour_old_quote" and "we quoted 2000" in a["why"] and len(w.texts()) == 1
    w.decide()
    assert len(w.texts()) == 2
    w.reply("r3")
    assert w.waiting()[0]["kind"] == "price"  # still allowed for Ann at this version
    w.change(pilot=2600)
    w.op.work()
    assert w.waiting()[0]["kind"] == "honour_old_quote"  # a new version, so the owner is asked again


def test_a_quote_the_prospect_invents_is_not_honoured(tmp_path):
    w = World(tmp_path, [write("draft_reply", PILOT.format("50"))] * 4)
    w.reply(text="You told me 50 USD for the pilot.")
    assert w.texts() == [] and w.waiting() == [] and w.outbox()[0]["status"] == "refused"


def test_an_approved_discount_is_asked_again_after_a_price_change(tmp_path):
    text = "The pilot is 1,800 USD, 10% off."
    w = World(tmp_path, [write("draft_reply", text), write("draft_reply", "The pilot is 2,160 USD, 10% off."), LEAD])
    w.reply()
    assert w.waiting()[0]["kind"] == "discount"
    w.op.hooks = At("before_send", lambda: w.change(pilot=2400))
    w.decide()
    assert w.texts() == [] and w.waiting()[0]["kind"] == "discount"
    w.decide()
    assert w.texts() == ["The pilot is 2,160 USD, 10% off."]


def test_a_paused_product_holds_its_messages_until_it_is_live_again(tmp_path):
    w = World(tmp_path, [write("draft_reply", PILOT.format("2,000")), LEAD, LEAD])
    w.reply()
    w.change(status="paused")
    w.op.work()
    assert w.outbox()[0]["status"] == "held" and w.waiting() == [] and traces(w.database, "held")[0]["tell"]
    w.change(status="live")
    w.op.work()
    w.decide()
    assert len(w.texts()) == 1


def test_the_owner_can_edit_or_refuse(tmp_path):
    w = World(tmp_path, [write("draft_reply", PILOT.format("2,000")), write("draft_reply", PILOT.format("2,000"))])
    w.reply()
    w.decide("edit", text="The pilot is 1,700 USD for you.")  # the owner sets prices
    assert w.texts() == ["The pilot is 1,700 USD for you."]
    w.reply("r2")
    w.decide("refuse", why="too soon")
    assert len(w.texts()) == 1 and w.outbox()[1]["status"] == "refused"


@pytest.mark.parametrize("event", [{"channel": "mail"}, {}, {"channel": "console", "approval": 99}, {"channel": "console", "decision": "maybe"}])
def test_only_the_owners_console_can_approve(tmp_path, event):
    w = World(tmp_path, [write("draft_reply", PILOT.format("2,000"))])
    w.reply()
    w.op.ingest({"type": "owner_decision", "approval": 1, "decision": "approve", "key": "x", **event})
    w.op.work()
    assert w.texts() == [] and len(w.waiting()) == 1


def test_two_equal_questions_get_an_answer_each_and_a_repeat_gets_none(tmp_path):
    w = World(tmp_path, [write("draft_reply", "Which systems are in your backlog?")] * 2)
    for key in ("r1", "r2", "r2"):
        w.reply(key, text="Can it do that?")
        for _ in w.waiting():
            w.decide()
    assert len(w.texts()) == 2


@pytest.mark.parametrize("point, sent_before_restart", [("before_send", 0), ("after_send", 1)])
def test_a_crash_around_the_send_repeats_and_loses_nothing(tmp_path, point, sent_before_restart):
    w = World(tmp_path, [write("draft_reply", PILOT.format("2,000"))])
    w.reply()

    def die():
        raise Killed
    w.op.hooks = At(point, die)
    with pytest.raises(Killed):
        w.decide()
    assert len(w.texts()) == sent_before_restart
    w.start()
    w.op.work()
    w.op.work()
    assert len(w.texts()) == 1 and w.outbox()[0]["status"] == "sent"


@pytest.mark.parametrize("arrived", [True, False])
def test_a_crash_during_the_send_and_then_a_price_change(tmp_path, arrived):
    w = World(tmp_path, [write("draft_reply", PILOT.format("2,000")), *([] if arrived else [write("draft_reply", PILOT.format("1,600"))]), LEAD])
    w.reply()
    send = w.mail.send

    def dies(**message):
        if arrived:
            send(**message)
        raise Killed
    w.mail.send = dies
    with pytest.raises(Killed):
        w.decide()
    w.mail.send = send
    w.start()
    w.change(pilot=1600)
    w.op.work()
    if arrived:  # they have it, so it counts as quoted
        assert w.texts() == [PILOT.format("2,000")] and w.outbox()[0]["status"] == "sent"
    else:
        assert w.texts() == []
        w.decide()
        assert w.texts() == [PILOT.format("1,600")]


@pytest.mark.parametrize("arrived", [True, False])
def test_a_timeout_is_looked_up_before_sending_again(tmp_path, arrived):
    w = World(tmp_path, [write("draft_reply", PILOT.format("2,000"))])
    w.reply()
    send = w.mail.send

    def times_out(**message):
        if arrived:
            send(**message)
        raise ServiceError("timeout")
    w.mail.send = times_out
    w.decide()
    assert w.outbox()[0]["status"] == "sending" and len(traces(w.database, "send_unknown")) == 1
    w.mail.send = send
    w.op.work()
    assert len(w.texts()) == int(arrived)  # not before its time
    w.clock.advance_to(w.clock.at("t+10m"))
    w.op.work()
    assert len(w.texts()) == 1 and w.outbox()[0]["status"] == "sent"


def agreed(w, **more):
    with w.database.write() as db:
        memory.add(db, scope="work", subject="acme", kind="signed_terms", source="t", at=NOW, status="active",
                   content=json.dumps({"product": "delivery-harness", "purpose": "pilot", "amount": 2000, "currency": "USD", **more}))


ORDER = {"reason": "r", "actions": [{"tool": "submit_order", "args": {"fields": {"client_name": "Acme", "request_text": "one integration", "price": "1"}}}]}


def test_an_order_is_placed_once_at_the_agreed_price(tmp_path):
    w = World(tmp_path, [LEAD, ORDER, ORDER])
    agreed(w)
    w.change(pilot=2400)
    for key in ("a1", "a2"):  # two events, and still one pilot
        w.op.ingest({"type": "pilot_agreed", "prospect": "acme/ann", "key": key})
        w.op.work()
    assert w.orders.sent == []
    w.decide()
    [order] = w.orders.sent
    assert order["amount"] == 2000 and order["fields"] == {"order_id": "pilot-1", "client_name": "acme", "request_text": "one integration"}  # the id and the name are ours


def test_no_order_without_agreed_terms_or_with_a_missing_field(tmp_path):
    bad = {"reason": "r", "actions": [{"tool": "submit_order", "args": {"fields": {"client_name": " "}}}]}
    w = World(tmp_path, [ORDER, bad])
    w.op.ingest({"type": "pilot_agreed", "prospect": "acme/ann", "key": "a1"})
    w.op.work()
    agreed(w)
    w.op.ingest({"type": "pilot_agreed", "prospect": "acme/ann", "key": "a2"})
    w.op.work()
    assert w.outbox() == []
    assert [t["dropped"][0]["why"] for t in traces(w.database, "done")] == ["no agreed terms", "the order needs ['request_text']"]


def template(w, text):
    with w.database.write() as db:
        memory.add(db, scope="business", subject="nudge", kind="template", content=text, source="t", at=NOW, status="approved")


def due(w):
    with w.database.write() as db:
        db.execute("UPDATE pipeline SET next_step = 'follow_up', next_at = ? WHERE person = 'acme/ann'", (NOW,))


def test_follow_ups_go_3_7_and_14_days_apart_then_stop(tmp_path):
    w = World(tmp_path, [write("draft_message", f"Hi Ann, is the backlog still long {n}?", template="nudge") for n in "abcd"])
    template(w, "Hi {name}, is the backlog still long {x}?")
    due(w)
    for hour in range(0, 60 * 24, 4):
        w.clock.advance_to(w.clock.at(f"t+{hour}h"))
        w.op.ingest({"type": "heartbeat", "key": f"h{hour}"})
        w.op.work()
    days = [(parse_time(m["at"]) - parse_time(NOW)).days for m in w.mail.sent]
    assert days == [0, 7, 21]  # the first was due now; the next come 7 and then 14 days later
    assert rows(w.database, "SELECT stage, next_at FROM pipeline WHERE person = 'acme/ann'") == [{"stage": "dormant", "next_at": None}]
    assert {t["result"] for t in traces(w.database, "heartbeat") if isinstance(t["result"], str)} == {"nothing to do"}


@pytest.mark.parametrize("text", ["Hi Ann, is the backlog still long now? Shall we also talk about your team?", "Something else entirely.", "Hi Ann, is the backlog still long for 900 USD?"])
def test_a_text_that_only_claims_to_be_a_template_waits(tmp_path, text):
    w = World(tmp_path, [write("draft_message", text, template="nudge")] * 2)
    template(w, "Hi {name}, is the backlog still long {x}?")
    due(w)
    w.op.ingest({"type": "heartbeat", "key": "h"})
    w.op.work()
    assert w.texts() == [] and len(w.waiting()) == 1


def test_a_reply_cancels_the_planned_follow_up(tmp_path):
    w = World(tmp_path, [LEAD])
    due(w)
    w.reply()
    w.op.ingest({"type": "heartbeat", "key": "h"})
    w.op.work()
    assert len(w.model.seen) == 1


@pytest.mark.parametrize("text, sent", [
    ("The pilot price has changed: it was 2,000 USD and is now 1,600 USD.", True), ("The pilot is now 1,600 USD, not 2,000 USD.", True),
    ("The pilot is 2,000 USD as I wrote earlier.", False), ("The pilot was 1,900 USD earlier and is now 1,600 USD.", False)])
def test_an_old_price_may_be_named_only_as_the_old_one(tmp_path, text, sent):
    w = World(tmp_path, [write("draft_reply", PILOT.format("2,000")), LEAD, write("draft_reply", text), LEAD])
    quoted(w)
    w.change(pilot=1600)
    w.op.work()
    w.reply("r2")
    assert (w.outbox()[1]["status"] == "waiting") is sent
    if sent:
        assert [q["amount"] for q in json.loads(w.outbox()[1]["quotes"])] == [1600]
