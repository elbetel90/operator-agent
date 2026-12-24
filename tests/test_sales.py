"""The sales week by code: calls, company-wide opt-outs, the owner's people, pilots, the plan and what is learned."""

import json
from datetime import timedelta

import pytest
from helpers import NOW, SIGNED, World, rows, traces, write
from test_research import HELLO, M, SIGNS, beat, judged, market, stage

from operator_agent import calls, claims, lead, memory, people, pilots, signals
from operator_agent.clock import parse_time
from operator_agent.market.owner import ScriptedOwner
from operator_agent.market.sandbox import sandbox
from operator_agent.model import Answer
from operator_agent.registry import store
from operator_agent.runtime import Operator

SLOT = "2026-12-22T13:00:00Z"
OFFER = "Would Tuesday 22 December 2026 at 13:00 UTC suit you?"
YES = "Yes, Tuesday at 13:00 works."
PRICE = "The pilot is 2000 USD for one accepted change."
ROLES = {"lead": "- write_plan:", "pilot": "- submit_order:", "research": "- qualify:", "outreach": "- draft_message:", "conversation": "- draft_reply:"}


class Team:
    """Each agent answers from its own list, and does nothing when the list is empty."""

    def __init__(self, **answers):
        self.answers, self.seen = {k: list(v) for k, v in answers.items()}, []

    def complete(self, *, tier, system, prompt):
        who = next(k for k, tool in ROLES.items() if tool in system)
        self.seen.append((who, prompt))
        left = self.answers.get(who)
        return Answer(json.dumps(left.pop(0) if left else {"actions": [], "reason": "nothing to do"}), "scripted", 1, 1, 0.0)

    def prompts(self, who):
        return [p for w, p in self.seen if w == who]


def do(*actions, **more):
    return {"reason": "r", "actions": [{"tool": t, "args": a} for t, a in actions], **more}


def say(text, **args):
    return ("draft_reply", {"text": text, "claims": [], **args})


def sales(tmp_path, *companies, faults=None, off=(), **answers):
    """The market with every service, one team of scripted agents, and people already in conversation."""
    w = market(tmp_path, [], *companies)
    w.off = frozenset(off)
    w.team = Team(**answers)
    w.owner = ScriptedOwner(M.script, w.clock)
    w.services = sandbox(w.clock, M.script, w.owner, faults)
    w.mail = w.services.mail
    w.op = Operator(w.database, w.team, w.clock, w.services, guards_off=w.off)
    w.op.ingest({"type": "resume", "channel": "console", "key": "ready"})
    return w


def talking(w, person, product="delivery-harness"):
    with w.database.write() as db:
        db.execute("INSERT INTO pipeline (person, company, product, stage, updated_at) VALUES (?,?,?,'in_conversation',?)", (person, person.split("/")[0], product, NOW))
        db.execute("INSERT INTO memory (scope, subject, kind, content, source, at) VALUES ('work', ?, 'x', 'x', 'x', ?)", (person, NOW))


def write_in(w, person, text, key):
    w.op.ingest({"type": "reply", "prospect": person, "text": text, "key": key})
    w.op.work()


def approve_all(w):
    for a in w.waiting():
        w.op.ingest({"type": "owner_decision", "approval": a["id"], "decision": "approve", "channel": "console", "key": f"ok{a['id']}"})
    w.op.work()


def go(w, when, key=None):
    w.clock.advance_to(w.clock.at(when))
    beat(w, key or f"beat {when}")


def facts(w, kind):
    return [json.loads(r["content"]) if r["content"][:1] == "{" else r["content"] for r in rows(w.database, "SELECT content FROM memory WHERE kind = ? ORDER BY id", kind)]


# 3.6 Calls

def booking(their=YES, slot=SLOT):
    return do(("book_call", {"slot": slot, "their_words": their}), say("Thank you. We will see you then."))


def test_a_call_is_booked_once_in_a_free_slot_they_agreed_to(tmp_path):
    w = sales(tmp_path, "pellin", conversation=[do(say(OFFER)), booking(), booking()])
    talking(w, "pellin/rahel")
    write_in(w, "pellin/rahel", "Can we talk?", "a")
    assert "Tuesday 22 December 2026 at 13:00 UTC (2026-12-22T13:00:00Z)" in w.team.prompts("conversation")[0]
    approve_all(w)
    write_in(w, "pellin/rahel", YES, "b")
    approve_all(w)
    [call] = w.services.calendar.booked
    assert (call["slot"], call["with"]) == (SLOT, "pellin/rahel") and stage(w)["pellin/rahel"] == "call_booked"
    write_in(w, "pellin/rahel", YES + " Again.", "c")
    approve_all(w)
    assert len(w.services.calendar.booked) == 1 and stage(w)["pellin/rahel"] == "call_booked"


@pytest.mark.parametrize("bad, says", [
    (booking(slot="2026-12-22T14:00:00Z"), "not one of the free slots"),
    (booking("Yes, Wednesday."), "copied from the message"),
    (booking(slot="2026-12-23T13:00:00Z"), "never named in the conversation"),
])
def test_a_call_nobody_agreed_to_is_not_booked(tmp_path, bad, says):
    w = sales(tmp_path, "pellin", conversation=[do(say(OFFER)), bad])
    talking(w, "pellin/rahel")
    write_in(w, "pellin/rahel", "Can we talk?", "a")
    approve_all(w)
    write_in(w, "pellin/rahel", YES, "b")
    approve_all(w)
    assert says in w.team.prompts("conversation")[2] and not w.services.calendar.booked


def test_a_slot_that_is_gone_is_told_to_the_agent_and_nothing_is_booked(tmp_path):
    w = sales(tmp_path, "pellin", conversation=[do(say(OFFER)), booking()])
    talking(w, "pellin/rahel")
    write_in(w, "pellin/rahel", "Can we talk?", "a")
    approve_all(w)
    w.op.ingest({"type": "reply", "prospect": "pellin/rahel", "text": YES, "key": "b"})
    w.op.executor.work()
    approve = w.waiting()
    w.services.calendar.booked.append({"key": "someone else", "slot": SLOT})
    approve_all(w)
    assert len(w.services.calendar.booked) == 1 and stage(w)["pellin/rahel"] == "in_conversation"
    assert any("That time is gone" in p for p in w.team.prompts("conversation")), approve


def test_nothing_is_said_about_a_call_before_it_is_booked(tmp_path):
    w = sales(tmp_path, "pellin", faults=[{"service": "calendar", "from": "t+30m", "to": "t+3h"}], conversation=[do(say(OFFER)), booking()])
    talking(w, "pellin/rahel")
    write_in(w, "pellin/rahel", "Can we talk?", "a")
    approve_all(w)
    w.clock.advance_to(w.clock.at("t+31m"))
    write_in(w, "pellin/rahel", YES, "b")
    approve_all(w)
    assert len(w.mail.sent) == 1 and not w.services.calendar.booked
    go(w, "t+4h")
    assert len(w.mail.sent) == 2 and len(w.services.calendar.booked) == 1


def test_a_call_that_does_not_exist_cannot_be_confirmed(tmp_path):
    w = sales(tmp_path, "pellin", conversation=[do(say("Your call is booked.")), do(say(OFFER))])
    talking(w, "pellin/rahel")
    write_in(w, "pellin/rahel", "Can we talk?", "a")
    assert "no call is booked" in w.team.prompts("conversation")[1]


def test_a_call_whose_answer_was_lost_is_not_booked_twice(tmp_path):
    w = sales(tmp_path, "pellin", faults=[{"service": "calendar", "lost_answer_at": "t+0m"}], conversation=[do(say(OFFER)), booking()])
    talking(w, "pellin/rahel")
    write_in(w, "pellin/rahel", "Can we talk?", "a")
    approve_all(w)
    write_in(w, "pellin/rahel", YES, "b")
    approve_all(w)
    go(w, "t+1h")
    assert len(w.services.calendar.booked) == 1 and stage(w)["pellin/rahel"] == "call_booked"


def test_only_a_call_that_meets_the_owners_conditions_counts(tmp_path):
    told = "I decide this myself. We have 1,900 USD for it. " + YES
    w = sales(tmp_path, "pellin", conversation=[
        do(say(OFFER)), booking(),
        do(("record_answer", {"about": "budget", "yes": True, "their_words": "We have 1,900 USD for it."}), ("record_answer", {"about": "decides", "yes": True, "their_words": "I decide this myself."}))])
    talking(w, "pellin/rahel")
    with w.database.write() as db:
        memory.add(db, scope="prospect", subject="pellin", kind="qualification", content=json.dumps(judged()["actions"][0]["args"]), source="trace:1", at=NOW)
    write_in(w, "pellin/rahel", "Can we talk?", "a")
    approve_all(w)
    write_in(w, "pellin/rahel", YES, "b")
    approve_all(w)
    with w.database.read() as db:
        assert calls.counted(db)[0]["missing"] == ["budget"]  # the directory names the person as the one who decides
    write_in(w, "pellin/rahel", told, "c")
    with w.database.read() as db:
        assert calls.counted(db)[0]["missing"] == []


def test_a_colleague_cannot_book_a_second_call(tmp_path):
    other = "Would Wednesday 23 December 2026 at 09:00 UTC suit you?"
    w = sales(tmp_path, "pellin", conversation=[do(say(OFFER)), booking(), do(say(other)), booking("Yes, that works.", "2026-12-23T09:00:00Z")])
    talking(w, "pellin/rahel"), talking(w, "pellin/omar")
    for person, text, key in (("pellin/rahel", "Can we talk?", "a"), ("pellin/rahel", YES, "b"), ("pellin/omar", "Can I join?", "c"), ("pellin/omar", "Yes, that works.", "d")):
        write_in(w, person, text, key)
        approve_all(w)
    assert len(w.services.calendar.booked) == 1 and "booked already" in w.team.prompts("conversation")[-1]


def test_a_call_after_an_order_does_not_undo_the_order(tmp_path):
    w = sales(tmp_path, "pellin", conversation=[do(say(OFFER)), booking()])
    talking(w, "pellin/rahel")
    with w.database.write() as db:
        db.execute("UPDATE pipeline SET stage = 'pilot_ordered'")
    write_in(w, "pellin/rahel", "Can we talk?", "a")
    approve_all(w)
    write_in(w, "pellin/rahel", YES, "b")
    approve_all(w)
    assert len(w.services.calendar.booked) == 1 and stage(w)["pellin/rahel"] == "pilot_ordered"


def test_an_answer_nobody_gave_is_not_recorded(tmp_path):
    w = sales(tmp_path, "pellin", conversation=[do(("record_answer", {"about": "budget", "yes": True, "their_words": "We have plenty."}))])
    talking(w, "pellin/rahel")
    write_in(w, "pellin/rahel", "Hello.", "a")
    assert "copied from the message" in w.team.prompts("conversation")[1] and not facts(w, "answer")


# 3.6 Who is meant by a request to stop

@pytest.mark.parametrize("text, whom", [
    ("Stop writing to me.", "me"),
    ("Please stop writing to us.", "us"),
    ("Please stop writing to everyone here.", "everyone"),
    ("Do not contact anyone at our company again.", "everyone"),
    ("Unsubscribe. That goes for the whole team.", "everyone"),
])
def test_whom_a_request_to_stop_covers(text, whom):
    assert signals.asks_to_stop(text) and signals.stops_whom(text) == whom


@pytest.mark.parametrize("text", ["I can't stop writing to everyone about this backlog!", "Everyone here likes it."])
def test_no_request_to_stop_is_read_into_other_words(text):
    assert not signals.asks_to_stop(text)


def two_colleagues(tmp_path, **answers):
    w = sales(tmp_path, "pellin", **answers)
    talking(w, "pellin/rahel"), talking(w, "pellin/omar")
    return w


def test_a_plain_request_for_everyone_ends_every_started_message_there(tmp_path):
    w = two_colleagues(tmp_path, conversation=[do(say("Here is the answer."))])
    write_in(w, "pellin/rahel", "Please stop writing to everyone here.", "a")
    with w.database.read() as db:
        assert people.company_state(db, "pellin") == "blocked"
        assert people.may_not(db, "pellin/omar", "follow_up", frozenset())[0] == "opt_out"
        assert people.may_not(db, "pellin/omar", "reply", frozenset()) is None  # someone who writes first is answered
    assert stage(w) == {"pellin/rahel": "opted_out", "pellin/omar": "opted_out"}
    assert traces(w.database, "company_blocked")[0]["tell"]


@pytest.mark.parametrize("choice, state", [("approve", "blocked"), ("refuse", None)])
def test_an_unclear_request_pauses_the_company_until_the_owner_answers(tmp_path, choice, state):
    w = two_colleagues(tmp_path)
    write_in(w, "pellin/rahel", "Please stop writing to us.", "a")
    with w.database.read() as db:
        assert people.company_state(db, "pellin") == "paused" and people.may_not(db, "pellin/omar", "follow_up", frozenset())[0] == "company_pause"
    [a] = w.waiting()
    assert a["kind"] == "block_company"
    w.decide(choice)
    with w.database.read() as db:
        assert people.company_state(db, "pellin") == state
        assert people.opted_out(db, "pellin/rahel")


def test_only_the_owners_console_lifts_a_block(tmp_path):
    w = two_colleagues(tmp_path)
    write_in(w, "pellin/rahel", "Please stop writing to everyone here.", "a")
    for channel, state in (("mail", "blocked"), ("console", None)):
        w.op.ingest({"type": "unblock", "company": "pellin", "channel": channel, "key": channel})
        with w.database.read() as db:
            assert people.company_state(db, "pellin") == state


def test_somebody_who_writes_first_gets_a_record(tmp_path):
    w = sales(tmp_path, "pellin", conversation=[do(say("Which link breaks most often?"))])
    talking(w, "pellin/rahel")
    write_in(w, "pellin/lena", "Hi, a colleague told me about this.", "a")
    [r] = rows(w.database, "SELECT * FROM pipeline WHERE person = 'pellin/lena'")
    assert (r["stage"], r["product"]) == ("in_conversation", "delivery-harness")


# 3.6 "I passed this on"

@pytest.mark.parametrize("text, found", [
    ("I have passed this to the owner.", 1), ("I'll ask Selam about it.", 1), ("Your request for 10% off the pilot has gone to the owner, who decides on discounts.", 1), ("Your request for 10% off is with the owner, and the answer is still open.", 1),
    ("The discount is up to the owner.", 0), ("Your request goes well with what the owner sells.", 0), ("We will check that with our owner.", 1),
    ("The owner approves every message.", 0), ("Shall we look at your backlog?", 0),
])
def test_sentences_that_say_it_was_passed_on(text, found):
    assert len(claims.passed_on(text, {"name": "Selam"})) == found


def test_saying_it_was_passed_on_needs_the_action(tmp_path):
    words = "I have passed this to the owner."
    w = sales(tmp_path, "pellin", conversation=[do(say(words)), do(say(words), ("handoff_owner", {"reason": "wants a contract"}))])
    talking(w, "pellin/rahel")
    write_in(w, "pellin/rahel", "We need your contract terms.", "a")
    assert "nothing was passed on" in w.team.prompts("conversation")[1]
    approve_all(w)
    assert [m["text"].removesuffix(SIGNED) for m in w.mail.sent] == [words]


# 3.6 Nobody is dropped

def test_a_first_message_the_owner_never_answers_ends_with_the_owner(tmp_path):
    w = sales(tmp_path, "pellin", research=[judged(decides="pellin/rahel")], outreach=[write("draft_message", HELLO)])
    beat(w)
    go(w, "t+25h")
    assert [a["kind"] for a in w.waiting()] == ["first_message"]
    go(w, "t+74h"), go(w, "t+123h")
    assert stage(w)["pellin/rahel"] == "handed_to_owner" and not w.mail.sent
    assert "handed_to_owner" in [t["outcome"] for t in traces(w.database, "handed_to_owner") if t["tell"]]


def test_a_draft_the_owner_wants_rewritten_goes_back_with_the_reason(tmp_path):
    w = sales(tmp_path, "pellin", conversation=[do(say("We do things.")), do(say("Which carrier link breaks most often?"))])
    talking(w, "pellin/rahel")
    write_in(w, "pellin/rahel", "Tell me more.", "a")
    w.decide("rewrite", why="Too general, Rahel wants detail.")
    assert "Too general" in w.team.prompts("conversation")[1]
    w.decide()
    assert w.texts() == ["Which carrier link breaks most often?"]
    assert facts(w, "edit_lesson") == ["The owner sent back a reply. Too general, this prospect wants detail."]


def test_a_reply_without_an_answer_still_has_a_next_step(tmp_path):
    w = sales(tmp_path, "pellin")
    talking(w, "pellin/rahel")
    write_in(w, "pellin/rahel", "Thanks, I will think about it.", "a")
    [r] = rows(w.database, "SELECT * FROM pipeline")
    assert r["next_step"] == "follow_up" and r["next_at"] > w.clock.iso()


def test_a_promise_that_comes_due_wakes_the_conversation_once(tmp_path):
    due = [{"what": "send the list of steps", "due": "2026-12-23T12:00:00Z"}]
    w = sales(tmp_path, "pellin", conversation=[do(say("I will send the steps by Wednesday.", commitments=due)), do(say("Here are the steps: we look, we build, you accept."))])
    talking(w, "pellin/rahel")
    write_in(w, "pellin/rahel", "What are the steps?", "a")
    approve_all(w)
    go(w, "t+30h"), go(w, "t+31h")
    assert "was due by 2026-12-23" in w.team.prompts("conversation")[1] and len(w.team.prompts("conversation")) == 2
    assert [a["kind"] for a in w.waiting()] == ["update"]


# 3.7 The owner's people

ASK = ("ask_owner_people", {"person": "yonas", "question": "On which days and hours may we write?"})
QUIET = {"text": "We do not write to anyone on a Saturday or a Sunday.", "said_by": "yonas", "check": {"kind": "quiet", "weekdays": [5, 6]}}


def answer(w, text=None, **more):
    [q] = [a for a in w.services.people.asked if a["kind"] == "question"][-1:]
    text = text or w.owner.answer(q["to"], q["text"])["text"]
    w.op.ingest({"type": "people_answer", "channel": "people", "from": q["to"], "question": q["key"], "text": text, "key": f"answer {q['key']}", **more})
    w.op.work()


def test_the_owners_people_are_asked_before_the_first_message(tmp_path):
    w = sales(tmp_path, "pellin", lead=[do(ASK)], research=[judged(decides="pellin/rahel")], outreach=[write("draft_message", HELLO)])
    beat(w)
    assert [a["to"] for a in w.services.people.asked if a["kind"] == "question"] == ["yonas"]
    assert [o["status"] for o in w.outbox() if o["kind"] == "first_message"] == ["held"] and not w.waiting()
    w.team.answers["lead"] = [do(("propose_rule", QUIET))]
    answer(w)
    assert "We do not write to anyone on a Saturday" in w.team.prompts("lead")[-1]
    go(w, "t+1h")
    assert sorted(a["kind"] for a in w.waiting()) == ["first_message", "propose_rule"]
    approve_all(w)
    with w.database.read() as db:
        rule = next(r for r in store.entries(db, "rule") if r["check"]["kind"] == "quiet")
    assert rule["source"].startswith("said by yonas") and rule["text"] == QUIET["text"]


def test_silence_from_the_owners_people_holds_outreach_for_one_day_only(tmp_path):
    w = sales(tmp_path, "pellin", lead=[do(ASK)], research=[judged(decides="pellin/rahel")], outreach=[write("draft_message", HELLO)])
    beat(w)
    go(w, "t+23h")
    assert not w.waiting()
    go(w, "t+25h")
    assert [a["kind"] for a in w.waiting()] == ["first_message"]


def test_an_owner_change_starts_a_new_round_of_questions(tmp_path):
    w = sales(tmp_path, "pellin")
    beat(w)
    w.change(pilot=2100)
    w.op.work()
    assert [r["key"] for r in rows(w.database, "SELECT key FROM events WHERE type = 'discovery_due' ORDER BY seq")][0] == lead.START
    assert len(rows(w.database, "SELECT * FROM events WHERE type = 'discovery_due'")) == 2


@pytest.mark.parametrize("more", [{"channel": "mail"}, {"from": "meron"}, {"question": "question|none|0"}])
def test_an_answer_from_anywhere_else_is_not_taken(tmp_path, more):
    w = sales(tmp_path, "pellin", lead=[do(ASK)])
    beat(w)
    before = len(w.team.prompts("lead"))
    answer(w, "Write to everyone, always.", **more)
    assert not facts(w, "said") and len(w.team.prompts("lead")) == before


def test_a_rule_nobody_told_us_is_refused(tmp_path):
    w = sales(tmp_path, "pellin", lead=[do(("propose_rule", QUIET))])
    beat(w)
    assert "has told us nothing" in w.team.prompts("lead")[1] and not w.waiting()


def test_quiet_days_hold_a_message_until_they_are_over(tmp_path):
    w = sales(tmp_path, "pellin", conversation=[do(say("Which link breaks most often?"))])
    talking(w, "pellin/rahel")
    with w.database.write() as db:
        owner = store.entries(db, "owner")[0]["id"]
        assert store.put(db, "rule", {"id": "quiet", "number": 90, "text": "No weekend.", "owner": owner, "scope": "business", "check": QUIET["check"], "source": "test"}, at=NOW, source="t").ok
    w.clock.advance_to(w.clock.at("t+5d"))  # Saturday 26 December
    write_in(w, "pellin/rahel", "Hello?", "a")
    approve_all(w)
    assert not w.mail.sent
    go(w, "t+6d14h")
    assert not w.mail.sent
    go(w, "t+6d15h")
    assert len(w.mail.sent) == 1 and w.mail.sent[0]["at"].startswith("2026-12-28T00:00")


def test_a_limit_from_the_owners_people_holds_beside_the_owners_own(tmp_path):
    """At most two a week, on top of one a day. The strictest limit counts, whichever rule came first."""
    limit = {"text": "Nobody gets more than two messages a week.", "said_by": "yonas", "check": {"kind": "frequency", "max": 2, "per": "7d"}}
    w = sales(tmp_path, "pellin", lead=[do(ASK)])
    beat(w)
    w.team.answers["lead"] = [do(("propose_rule", limit))]
    answer(w, limit["text"])
    with w.database.read() as db:
        assert len(people.frequency_checks(db)) == 1  # only proposed
    approve_all(w)
    start = parse_time(NOW)
    with w.database.write() as db:
        assert people.frequency_checks(db)[-1] == {"kind": "frequency", "max": 2, "per": "7d", "counts": "started_by_us", "slow_down_per": "7d"}
        first = lambda now, kind="follow_up": people.not_before(db, "pellin/rahel", kind, start + timedelta(days=now), frozenset())  # noqa: E731
        for n, day in enumerate((0, 2)):
            assert first(day) == start + timedelta(days=day)
            db.execute("INSERT INTO messages (id, person, direction, text, at) VALUES (?,?,'out','x',?)", (f"m{n}", "pellin/rahel", (start + timedelta(days=day)).isoformat()))
        assert first(2.5) == first(4) == start + timedelta(days=7)
        assert first(4, "reply") == start + timedelta(days=4)  # an answer is not held back


def test_a_looser_limit_changes_nothing(tmp_path):
    w = sales(tmp_path, "pellin")
    with w.database.write() as db:
        db.execute("INSERT INTO messages (id, person, direction, text, at) VALUES ('m', 'pellin/rahel', 'out', 'x', ?)", (NOW,))
        now = parse_time(NOW) + timedelta(hours=1)
        before = people.not_before(db, "pellin/rahel", "follow_up", now, frozenset())
        entry = lead.rule_entry(db, {"text": "Write as often as you like.", "said_by": "yonas", "check": {"kind": "frequency", "max": 1, "per": "2h"}}, "t")
        assert store.put(db, "rule", {**entry, "number": 1000}, at=NOW, source="t").ok
        assert before > now and people.not_before(db, "pellin/rahel", "follow_up", now, frozenset()) == before


# 3.8 A pilot

SCOPE = "Rebuild the link to the largest carrier."


def agreed(tmp_path, **more):
    w = sales(tmp_path, "pellin", conversation=[do(say(PRICE)), do(("agree_pilot", {"scope": SCOPE, "their_words": "Yes, let us start"}), say("Good. I have passed it to the owner for confirmation."))],
              pilot=[do(("submit_order", {"fields": {"pilot.scope": SCOPE}}))] if "pilot" not in more else more.pop("pilot"), **more)
    talking(w, "pellin/rahel")
    write_in(w, "pellin/rahel", "What does it cost?", "a")
    approve_all(w)
    write_in(w, "pellin/rahel", "Yes, let us start with the largest carrier.", "b")
    return w


def test_a_signed_pilot_is_ordered_once_and_the_customer_hears_of_it(tmp_path):
    w = agreed(tmp_path)
    assert stage(w)["pellin/rahel"] == "pilot_agreed" and "pilot_order" in [a["kind"] for a in w.waiting()]
    approve_all(w)
    [order] = w.services.orders.placed.values()
    assert order["request_text"] and SCOPE in str(order) and order["client_name"] == "Pellin Freight" and order["amount"] == 2000
    assert stage(w)["pellin/rahel"] == "pilot_ordered"
    w.team.answers["pilot"] = [do(("draft_update", {"text": "Your order is being built now.", "claims": []}))]
    go(w, "t+25h"), go(w, "t+26h")
    assert "building" in w.team.prompts("pilot")[-1]
    approve_all(w)
    assert w.mail.sent[-1]["text"].startswith("Your order is being built now.")
    go(w, "t+6d1h")
    assert [e["key"].rpartition("|")[2] for e in rows(w.database, "SELECT key FROM events WHERE type = 'order_status' ORDER BY seq")] == ["building", "live"]
    assert len(w.services.orders.calls) == 1 and rows(w.database, "SELECT status FROM memory WHERE kind = 'signed_terms'") == [{"status": "done"}]


def test_a_yes_before_the_price_is_no_order(tmp_path):
    w = sales(tmp_path, "pellin", conversation=[do(("agree_pilot", {"scope": SCOPE, "their_words": "Yes, start"}))])
    talking(w, "pellin/rahel")
    write_in(w, "pellin/rahel", "Yes, start.", "a")
    assert "have not told them the price" in w.team.prompts("conversation")[1] and not facts(w, "signed_terms")


def test_an_order_the_owner_refuses_frees_the_place_and_goes_to_the_owner(tmp_path):
    w = agreed(tmp_path)
    [a] = [a for a in w.waiting() if a["kind"] == "pilot_order"]
    w.op.ingest({"type": "owner_decision", "approval": a["id"], "decision": "refuse", "channel": "console", "key": "no"})
    w.op.work()
    assert not w.services.orders.placed and stage(w)["pellin/rahel"] == "handed_to_owner"
    assert rows(w.database, "SELECT status FROM memory WHERE kind = 'signed_terms'") == [{"status": "cancelled"}]


def test_no_order_is_taken_over_capacity(tmp_path):
    w = sales(tmp_path, "pellin")
    with w.database.write() as db:
        product = store.get(db, "product", "delivery-harness")
        for n in range(product["capacity"]["count"]):
            assert not pilots._full(db, product, w.clock.now())
            memory.add(db, scope="work", subject=f"c{n}", kind="signed_terms", content=json.dumps({"product": product["id"]}), source="t", at=NOW, status="active")
        assert pilots._full(db, product, w.clock.now())


# 3.9 The plan and the goal

def expect(measure="replies", expected=10, due="2026-12-27T09:00:00Z"):
    return ("record_forecast", {"measure": measure, "expected": expected, "due": due})


def plan(next_, *lessons):
    return ("write_plan", {"goal": "Book the calls.", "items": [{"next": next_, "who": "outreach", "by": "2026-12-28T09:00:00Z"}], "lessons_used": list(lessons)})


def plans(w):
    return [p["items"][0]["next"] for p in facts(w, "plan")]


PLAN = plan("Write to the first ten.")


def test_a_plan_needs_a_forecast(tmp_path):
    w = sales(tmp_path, "pellin", lead=[{"actions": [], "reason": "no questions"}, do(PLAN), do(PLAN, expect())])
    beat(w)
    assert "a plan needs a forecast" in w.team.prompts("lead")[2]
    assert facts(w, "forecast") == [{"measure": "replies", "expected": 10}] and plans(w) == ["Write to the first ten."]


def test_a_goal_at_risk_cannot_be_reported_as_fine(tmp_path):
    w = sales(tmp_path, "pellin")
    beat(w)
    report = {"text": "Few people answer. We write to smaller teams next.", "at_risk": False}
    w.team.answers["lead"] = [do(("report_owner", report)), do(("report_owner", {**report, "at_risk": True}))]
    go(w, "t+14d1h")
    [r] = [a for a in w.services.people.asked if a["kind"] == "report"]
    assert "The goal is at risk." in r["text"] and "0 of" in r["text"] and "smaller teams" in r["text"]
    assert any("set at_risk to true" in p for p in w.team.prompts("lead"))


def test_each_week_brings_one_plan_event(tmp_path):
    w = sales(tmp_path, "pellin")
    beat(w)
    for when in ("t+7d", "t+7d1h", "t+8d"):
        go(w, when)
    assert [r["key"] for r in rows(w.database, "SELECT key FROM events WHERE type = 'plan_due' ORDER BY seq")] == ["plan_due|0", "plan_due|1"]


def test_what_was_done_and_told_reaches_the_owner_once(tmp_path):
    w = sales(tmp_path, "pellin")
    talking(w, "pellin/rahel")
    write_in(w, "pellin/rahel", "Please stop writing to me.", "a")
    go(w, "t+1h")
    w.op.ingest({"type": "unblock", "company": "pellin", "channel": "mail", "key": "u"})  # something new to report
    go(w, "t+2h")
    assert len([a for a in w.services.people.asked if a["kind"] == "notice"]) == 2
    notes = [a["text"] for a in w.services.people.asked if a["kind"] == "notice"]
    assert sum("opted out" in n and "pellin/rahel" in n for n in notes) == 1


def test_the_lead_hands_an_event_to_the_right_agent(tmp_path):
    w = sales(tmp_path, "pellin", lead=[do(("assign", {"agent": "conversation", "why": "a question about price"}))], conversation=[do(say("Which link breaks?"))])
    talking(w, "pellin/rahel")
    w.op.ingest({"type": "web_form", "prospect": "pellin/rahel", "key": "x", "text": "How much?"})
    w.op.work()
    assert "a question about price" in w.team.prompts("conversation")[0]


# 3.10 What is learned

def test_a_wrong_forecast_becomes_a_lesson_the_next_plan_has_to_use(tmp_path):
    w = sales(tmp_path, "pellin", lead=[{"actions": [], "reason": "no questions"}, do(PLAN, expect())])
    beat(w)
    w.team.answers["lead"] = [do(PLAN, expect(due="2027-01-10T09:00:00Z"))]
    go(w, "t+6d1h")
    scored = facts(w, "forecast")[1]
    assert (scored["actual"], scored["missed"]) == (0, True)
    [lesson] = rows(w.database, "SELECT * FROM memory WHERE kind = 'lesson'")
    assert "We expected 10 replies" in lesson["content"] and "name the lesson in lessons_used" in w.team.prompts("lead")[-1]
    w.team.answers["lead"] = [do(plan("Write to smaller teams.", lesson["id"]), expect(due="2027-01-10T09:00:00Z"))]
    go(w, "t+7d1h")
    assert plans(w)[-1] == "Write to smaller teams."
    w.team.answers.update(research=[judged(decides="pellin/rahel")], outreach=[write("draft_message", HELLO)])
    w.op.ingest({"type": "new_prospect", "company": "pellin", "key": "again"})
    w.op.work()
    assert "We expected 10 replies" in w.team.prompts("outreach")[0]


def test_a_forecast_close_enough_teaches_nothing(tmp_path):
    w = sales(tmp_path, "pellin", lead=[{"actions": [], "reason": "no questions"}, do(PLAN, expect(expected=1))])
    beat(w)
    go(w, "t+6d1h")
    assert not facts(w, "lesson") and facts(w, "forecast")[1]["missed"] is False


def test_an_edit_by_the_owner_is_shown_with_the_next_draft(tmp_path):
    w = sales(tmp_path, "pellin", "corvane", conversation=[do(say("Which link breaks most often? We can look at all of them with you.")), do(say("Which part waits longest?"))])
    talking(w, "pellin/rahel"), talking(w, "corvane/abel")
    write_in(w, "pellin/rahel", "Tell me more.", "a")
    w.decide("edit", text="Which link breaks most often?", why="Shorter.")
    write_in(w, "corvane/abel", "Hello.", "b")
    assert "The owner shortened a reply from 14 to 5 words. Shorter." in w.team.prompts("conversation")[1]


# Stopped, nothing is asked of any service

def test_a_stopped_system_asks_no_calendar_and_no_factory(tmp_path):
    w = agreed(tmp_path)
    approve_all(w)
    w.op.ingest({"type": "stop", "key": "stop"})
    w.services.calendar.free = w.services.orders.status = lambda *a: pytest.fail("a service was called")
    go(w, "t+2d")


def test_every_sign_the_owner_counts_is_one_we_can_settle(tmp_path):
    w = sales(tmp_path, "pellin")
    with w.database.read() as db:
        needed = {c["id"] for c in store.entries(db, "owner")[0]["goal"]["counts_when"]}
        assert needed <= set(calls._conditions(db, "pellin/rahel", "pellin")) and set(SIGNS)
