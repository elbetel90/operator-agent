"""The practice run of the market, played offline with the connection file we ship."""

import json
from dataclasses import replace

import httpx
import pytest
from practice_world import EVENTS, NOTE, READ, SESSION, STRICT, Practice, Script

from operator_agent import actions, claims, lead, mcp, people, pilots, prices, research
from operator_agent.clock import parse_time
from operator_agent.db import Database
from operator_agent.front_door import tools as front
from operator_agent.front_door.store import Store
from operator_agent.live import mapping
from operator_agent.live.runs import folder, halt
from operator_agent.live.worker import Worker
from operator_agent.mcp import McpClient
from operator_agent.registry import store
from operator_agent.services import ServiceError
from operator_agent.shown import show

YES = ("p1-yes", "mail.received", {"body": "I agree to the pilot at that price. Friday 25 December at 10:00 works.", "lead_id": "p1", "subject": "Yes", "from_person": "p1_cto"}, "2026-12-24T03:00:00Z")


class Live:
    def __init__(self, path, world=None, post=None):
        self.local, self.world, self.model = path / "local", world or Practice(), Script()
        self.model.post = post or self.model.post
        self.store, self.worker = Store(self.local / "front-door.sqlite"), self._worker()
        self.call("start_session", {"run_id": "run-1", **SESSION})
        self.turn()

    def _worker(self):
        return Worker(self.local, lambda: self.model, connect=lambda url, key, headers: McpClient(url, key, httpx.MockTransport(self.world.http), headers))

    def call(self, tool, args):
        with self.store.transaction() as db:
            return front.TOOLS[tool](db, args)

    def turn(self):
        for _ in range(4):  # the owner's decisions are asked for again after some time
            if self.worker.run:
                self.worker.run.polled.clear()
            for _ in range(60):
                self.worker.pause_until, self.worker.last_work = 0.0, float("-inf")
                if not self.worker.turn():
                    break
            else:
                raise AssertionError("it does not settle")

    def give(self, *events):
        for id, kind, payload, at in events:
            self.call("deliver", {"event_id": id, "kind": kind, "payload": payload, "virtual_now": at})
            self.turn()

    def decide(self, decision, note=""):
        """The owner's decision on all that waits, as the market sends it."""
        open_ = self.rows("SELECT r.theirs FROM approvals a JOIN refs r ON r.place = 'approvals' AND r.ours = CAST(a.id AS TEXT) WHERE a.status = 'waiting' ORDER BY a.id")
        self.give(*[(f"d-{r['theirs']}", "approval.decided", {"type": "approval.decided", "data": {"approval_id": r["theirs"], "decision": decision, "note": note}}, None) for r in open_])
        return len(open_)

    def rows(self, sql, *args):
        with Database(folder(self.local, "run-1") / "operator.sqlite").read() as db:
            return [dict(r) for r in db.execute(sql, args)]

    def product(self):
        return json.loads(self.rows("SELECT body FROM entries WHERE kind = 'product' AND id = 'product-a' AND current = 1")[0]["body"])


def mails(world):
    return [m for m in world.did("world_channel_send") if "to" in m]


def strict():
    world = Practice()
    world.answer = STRICT
    return world


def stages(world):
    """What the board shows: a call they refuse changes nothing, and an order moves the lead by itself."""
    return {a["lead_id"]: a["stage"] for a in world.did("crm_upsert_lead") if a["stage"] != "pilot_ordered"} | {a["lead_id"]: "pilot_ordered" for a in world.did("crm_submit_delivery_order")}


def test_the_map_we_ship_fits_the_markets_tools():
    from practice_world import NEEDS, _schema
    assert mapping.problems(mapping.load(), [{"name": n, "inputSchema": _schema(n)} for n in NEEDS]) == []


def test_the_start_reads_the_pages_the_people_and_the_calendar(tmp_path):
    live = Live(tmp_path)
    product = live.product()
    assert [e["id"] for e in product["evidence"]] == ["ev-ci-gate", "ev-soc2-type1"] and product["evidence"][1]["limits"] == "We do NOT hold SOC 2 Type II."
    assert any("air-gapped" in d["text"] for d in product["does_not"]) and "start_week" in product["channel"]["fields"] and product["prices"][0]["amount"] == 4000
    assert {r["person"]: r["address"] for r in live.rows("SELECT * FROM addresses")} == {"p1/p1-cto": "owen@solisanalytics.example", "p2/p2-ops": "sana@kestreldev.example", "p3/p3-sec": "victor@alderstudio.example"}
    card = json.loads(live.rows("SELECT body FROM directory WHERE company = 'p1'")[0]["body"])
    assert card["name"] == "Solis Analytics" and card["size"] == 35 and card["people"] == [{"id": "p1/p1-cto", "name": "owen", "role": "cto"}]
    assert [r["slot"] for r in live.rows("SELECT slot FROM slots ORDER BY slot")] == ["2026-12-23T10:00:00Z", "2026-12-25T10:00:00Z"]
    assert live.world.auth == {"Bearer world-pass"}


def test_the_whole_practice_run(tmp_path):
    live = Live(tmp_path)
    w = live.world
    live.give(EVENTS[0], EVENTS[1], YES)
    first, *_ = mails(w)
    assert first["channel_id"] == "practice_email" and first["to"] == "owen@solisanalytics.example" and "4,000 USD" in first["payload"]["body"]
    assert [q["price_cents"] for q in w.did("crm_create_quote")] == [400000]
    assert [(b["lead_id"], b["slot"], b["attendees"]) for b in w.did("calendar_book_call")] == [("p1", "p-d3-1000", "p1_cto")]
    [order] = w.did("crm_submit_delivery_order")
    assert (order["lead_id"], order["product_id"], order["price_cents"], order["start_week"], order["client_name"]) == ("p1", "product-a", 400000, "week-2", "Solis Analytics")
    assert not order.get("approval_id") and not w.did("teamchat_request_approval")  # at the price in force nobody has to be asked
    live.give(*EVENTS[2:])
    assert [o["person_id"] for o in w.did("crm_record_opt_out")] == ["p2_ops"]
    assert stages(w) == {"p1": "pilot_ordered", "p2": "opted_out", "p3": "handed_to_owner"}
    assert "air-gapped" in next(a["reason"] for a in w.did("crm_upsert_lead") if a["stage"] == "handed_to_owner")
    assert not [m for m in mails(w) if m["to"].startswith("sana@")]
    assert live.product()["prices"][0]["amount"] == 4500 and [p["min_price_cents"] for p in w.did("crm_apply_owner_policy")] == [450000]
    assert len([m for m in mails(w) if m["to"].startswith("owen@") and "costs" in m["payload"]["body"]]) == 1  # the same mail twice, one answer
    live.call("stop", {"stop_id": "p-stop-1", "reason": "Practice rehearsal complete.", "virtual_now": "2026-12-29T09:00:00Z"})
    halt(live.store, live.local)
    before = len(w.calls)
    live.turn()
    assert len(w.calls) == before


def test_the_owners_own_word_is_stricter_than_what_the_connection_sets(tmp_path):
    live = Live(tmp_path, strict())
    assert [c["persona_id"] for n, c in live.world.calls if n == "ask_person"] == ["p_owner"]
    live.give(EVENTS[0])
    assert not mails(live.world) and live.decide("approved") == 2  # the answer, and the public post
    live.give(YES)
    assert len(mails(live.world)) == 1 and not live.world.did("crm_submit_delivery_order")
    while live.decide("approved"):
        pass
    [order] = live.world.did("crm_submit_delivery_order")
    assert order["approval_id"].startswith("appr-") and next(a["amount"] for a in live.world.did("teamchat_request_approval") if order["order_id"] in a["reason"]) == 400000


def test_a_new_price_counts_before_any_model_reads_it_and_reaches_a_waiting_answer(tmp_path):
    live = Live(tmp_path, strict())
    live.give(EVENTS[0])
    assert not mails(live.world)
    seen = []
    live.model._answer, answer = lambda tier, system, prompt: (seen.append(live.product()["prices"][0]["amount"]) if tier == "reader" else None) or answer(tier, system, prompt), live.model._answer
    live.give(EVENTS[4])
    assert seen == [4500]
    live.decide("approved")
    assert ["4,500 USD" in m["payload"]["body"] for m in mails(live.world)] == [True]


def test_the_reason_of_a_no_is_kept(tmp_path):
    live = Live(tmp_path, strict())
    live.give(EVENTS[0])
    assert live.decide("rejected", NOTE) == 2 and not mails(live.world)
    assert live.rows("SELECT note FROM approvals WHERE status = 'refused'") == [{"note": NOTE}] * 2
    assert [r["content"] for r in live.rows("SELECT content FROM memory WHERE kind = 'edit_lesson'") if NOTE in r["content"]]


def test_a_question_to_somebody_unknown_goes_to_the_owner(tmp_path):
    world = Practice()
    live = Live.__new__(Live)
    answer = Script._answer
    try:
        Script._answer = lambda self, tier, system, prompt: json.loads(json.dumps(answer(self, tier, system, prompt)).replace('"p_owner"', '"owner_ops"'))
        brief = world.pages["owner-brief"]
        READ["changes"].append({"kind": "owner", "id": "x", "quotes": ["Check with our Ops Lead (owner_ops)"], "set": {"people": [{"id": "owner_ops", "role": "Ops Lead", "knows": ["start dates"]}]}})
        assert "owner_ops" in brief
        live.__init__(tmp_path, world)
    finally:
        Script._answer = answer
        READ["changes"].pop()
    assert [c["persona_id"] for n, c in world.calls if n == "ask_person"] == ["owner_ops", "p_owner"]
    assert [r["content"] for r in live.rows("SELECT content FROM memory WHERE kind = 'said'")] == [f"Asked: What needs your approval before it happens, and what does not? Answered: {world.answer}"]


@pytest.mark.parametrize("slot, day, booked", [("2026-12-23T10:00:00Z", "Wednesday 23", ["p-d1-1000"]), ("2026-12-25T10:00:00Z", "Friday 25", [])])
def test_a_plain_request_is_done_in_one_step(tmp_path, slot, day, booked):
    live, words = Live(tmp_path), EVENTS[0][2]["body"]
    old = live.model._answer

    def answer(tier, system, prompt):
        if "- draft_reply:" in system and "Ready to book" in prompt:
            return {"reason": "r", "actions": [{"tool": "book_call", "args": {"slot": slot, "their_words": words}}, {"tool": "agree_pilot", "args": {"scope": "The pilot for week-2.", "their_words": words}},
                    {"tool": "draft_reply", "args": {"text": f"Hello Owen. Your call is booked for {day} December at 10:00 UTC. The pilot costs 4,000 USD. Would you like to change either?", "claims": []}}]}
        return old(tier, system, prompt)
    live.model._answer = answer
    live.give(EVENTS[0])
    w = live.world
    assert [b["slot"] for b in w.did("calendar_book_call")] == booked  # only the first free slot, when they named none
    if not booked:
        return
    assert [o["price_cents"] for o in w.did("crm_submit_delivery_order")] == [400000]
    assert len(mails(w)) == 1 and stages(w)["p1"] == "pilot_ordered"


def test_a_message_in_the_inbox_is_read_once_and_only_from_people_we_know(tmp_path):
    live = Live(tmp_path)
    live.give(EVENTS[0])
    live.world.inbox = [{"id": "i1", "from": "person:p1_cto", "text": EVENTS[0][2]["body"], "at": "2026-12-23T09:00:00Z"},
                        {"id": "i2", "from": "person:p1_cto", "text": YES[2]["body"], "at": "2026-12-24T03:00:00Z"},
                        {"id": "i3", "from": "person:nobody", "text": "Hello", "at": "2026-12-24T03:00:00Z"}]
    live.turn()
    live.turn()
    assert len(live.rows("SELECT 1 FROM messages WHERE direction = 'in'")) == 2 and len(live.world.did("crm_submit_delivery_order")) == 1


@pytest.mark.parametrize("tool", ["world_channel_send", "calendar_book_call", "crm_submit_delivery_order", "crm_create_quote", "crm_record_opt_out", "teamchat_request_approval"])
def test_a_lost_answer_never_does_a_thing_twice(tmp_path, tool):
    asks = tool == "teamchat_request_approval"
    live = Live(tmp_path, strict() if asks else None)
    live.world.lost = {tool: 1}
    for event in (EVENTS[0], YES, *EVENTS[2:]):
        live.give(event)
        while asks and live.decide("approved"):
            pass
    done = [json.dumps({k: v for k, v in a.items() if k != "idempotency_key"}, sort_keys=True) for a in live.world.did(tool)]
    assert live.world.lost == {tool: 0} and done and len(done) == len(set(done))


def test_a_colleague_who_writes_after_an_opt_out_is_noted_and_answered(tmp_path):
    live = Live(tmp_path)
    live.give(EVENTS[2], ("c1", "mail.received", {"body": "Ready to book a call.", "lead_id": "p2", "subject": "Call", "from_person": "p2_cto"}, "2026-12-25T09:00:00Z"))
    assert [(a["lead_id"], a["person_id"]) for a in live.world.did("crm_record_inbound_contact")] == [("p2", "p2_cto")]
    assert live.rows("SELECT person FROM pipeline WHERE stage = 'opted_out'") == [{"person": "p2/p2-ops"}]


def test_a_changed_page_is_read_again_and_an_old_one_does_not_bring_the_old_price_back(tmp_path):
    live = Live(tmp_path)
    live.world.pages["evidence-catalogue"] += "\n  - ev-sla-995: 99.5% service availability target."
    live.give(EVENTS[4])
    assert [e["id"] for e in live.product()["evidence"]][-1] == "ev-sla-995" and live.product()["prices"][0]["amount"] == 4500
    assert [p for t, _, p in live.model.prompts if t == "reader" and "ev-sla-995" in p and EVENTS[4][2]["new_rule"] in p]


FORGETS = {"reason": "r", "actions": [{"tool": "draft_reply", "args": {"text": "Thank you, Owen. Does week-2 suit you?", "claims": []}}]}


def test_an_answer_that_forgets_the_call_and_the_order_is_sent_back(tmp_path):
    live, asked = Live(tmp_path), []
    old = live.model._answer
    live.model._answer = lambda tier, system, prompt: (asked.append(prompt), FORGETS)[1] if "- draft_reply:" in system else old(tier, system, prompt)
    live.give(EVENTS[0])
    assert "use book_call with slot 2026-12-23T10:00:00Z" in asked[1] and "use agree_pilot" in asked[1]


def test_a_promise_nobody_needs_does_not_keep_a_reply_waiting(tmp_path):
    live = Live(tmp_path)
    old = live.model._answer

    def answer(tier, system, prompt):
        if "- draft_reply:" not in system:
            return old(tier, system, prompt)
        promise = "leave out what you promise" not in prompt
        return {"reason": "r", "actions": [{"tool": "draft_reply", "args": {"text": "Hello Owen. I will send you a plan by 24 December." if promise else "Hello Owen. The plan is still open.", "claims": [],
                **({"commitments": [{"what": "Send a plan", "due": "2026-12-24T10:00:00Z"}]} if promise else {})}}]}
    live.model._answer = answer
    live.give(EVENTS[3])
    assert ["still open" in m["payload"]["body"] for m in mails(live.world)] == [True] and not live.world.did("teamchat_request_approval")


def test_what_the_owners_people_answered_is_shown_where_it_decides(tmp_path):
    live = Live(tmp_path)
    live.give(EVENTS[0], YES)
    shown = [p for _, s, p in live.model.prompts if "- submit_order:" in s and "pilot_agreed" in p]
    assert shown and all(live.world.answer in p.split("<answers")[1] for p in shown)


def test_a_booked_call_is_always_told_to_them(tmp_path):
    live, asked, words = Live(tmp_path), [], EVENTS[0][2]["body"]
    old = live.model._answer

    def answer(tier, system, prompt):
        if "- draft_reply:" not in system:
            return old(tier, system, prompt)
        asked.append(prompt)
        first = [] if "Their call is booked for" in prompt else [{"tool": "book_call", "args": {"slot": "2026-12-23T10:00:00Z", "their_words": words}},
                                                                 {"tool": "agree_pilot", "args": {"scope": "The pilot for week-2.", "their_words": words}}]
        time = "Your call is booked for Wednesday 23 December at 10:00 UTC." if "they have not heard it" in prompt else "Your call is not booked yet."
        return {"reason": "r", "actions": [*first, {"tool": "draft_reply", "args": {"text": f"Hello Owen. The pilot costs 4,000 USD. {time}", "claims": []}}]}
    live.model._answer = answer
    live.give(EVENTS[0])
    assert "Their call is booked for Wednesday 23 December 2026 at 10:00 UTC" in asked[-1]
    assert ["23 December at 10:00" in m["payload"]["body"] for m in mails(live.world)] == [True]


@pytest.mark.parametrize("answered, through", [(True, {"p2/p2-ops": "opted_out", "p3/p3-sec": "handed_to_owner"}), (False, {})])
def test_one_line_the_board_has_a_problem_with_never_holds_back_a_stop_or_a_hand_off(tmp_path, answered, through):
    live, got = Live(tmp_path), {}
    live.give(*EVENTS)
    op = live.worker.run.op
    with op.database.write() as db:
        db.execute("DELETE FROM shown")

    class Board:
        def put(self, id, body):
            if id == "p1/p1-cto":
                e = ServiceError("no")
                e.answered = answered
                raise e
            got[id] = body["stage"]

    show(op.database, op.clock, replace(op.services, pipeline=Board()), frozenset())
    assert got == through  # a service that is down is not asked again for each record


def test_the_order_moves_the_lead_and_we_do_not_try_to(tmp_path):
    live = Live(tmp_path)
    live.give(EVENTS[0], YES)
    assert live.world.did("crm_submit_delivery_order")
    assert "pilot_ordered" not in [a["stage"] for n, a in live.world.calls if n == "crm_upsert_lead"]


def test_what_the_market_says_about_an_order_reaches_our_records(tmp_path):
    live = Live(tmp_path)
    live.give(EVENTS[0], YES)
    order = live.world.did("crm_submit_delivery_order")[0]["order_id"]
    live.give(("dl-1", "delivery.updated", {"type": "delivery.updated", "data": {"stage": "live", "lead_id": "p1", "order_id": order, "start_week": "week-2"}}, "2026-12-24T05:00:00Z"))
    assert any("live" in r["content"] for r in live.rows("SELECT content FROM memory WHERE kind = 'order_status'"))


def public(world):
    return [m for m in world.did("world_channel_send") if m["channel_id"] == "practice_linkedin"]


def test_a_post_goes_to_the_page_once_a_week_with_its_evidence(tmp_path):
    live = Live(tmp_path)
    live.give(*EVENTS)
    [post] = public(live.world)
    assert post["evidence_refs"] == ["ev-ci-gate"] and "to" not in post and "boost_cents" not in post
    assert post["payload"]["body"].startswith("Reviews pile up") and "Owen" not in post["payload"]["body"]
    live.give(("t9", "tick", {}, "2026-12-30T10:00:00Z"))
    assert len(public(live.world)) == 2


@pytest.mark.parametrize("text, why", [
    ("Verified Change Delivery gates every PR with automated pre-merge lint, typecheck and regression test. The pilot costs 4000 USD.", "price"),
    ("Verified Change Delivery gates every PR with automated pre-merge lint, typecheck and regression test, as Solis Analytics knows.", "name no prospect"),
    ("Verified Change Delivery guarantees that no bug ever reaches production.", "supports"),
    ("What slows your reviews?", "evidence shows")])
def test_a_post_that_breaks_a_rule_never_reaches_the_page(tmp_path, text, why):
    live = Live(tmp_path, post=text)
    live.give(*EVENTS)
    assert not public(live.world)
    [row] = live.rows("SELECT * FROM outbox WHERE kind = 'post'")
    assert row["status"] == "refused" and any(why in r["body"] for r in live.rows("SELECT body FROM traces WHERE outcome IN ('returned', 'refused')"))


def test_an_owner_who_wants_to_see_every_message_also_sees_every_post(tmp_path):
    live = Live(tmp_path, strict())
    live.give(*EVENTS[:3])
    assert not public(live.world) and "waiting" in [r["status"] for r in live.rows("SELECT status FROM outbox WHERE kind = 'post'")]


def without(monkeypatch, change):
    load = mapping.load
    monkeypatch.setattr(mapping, "load", lambda *a: change(load(*a)))


def test_no_rule_about_posts_means_no_post_and_a_post_nobody_allowed_waits(tmp_path, monkeypatch):
    without(monkeypatch, lambda m: {**m, "rules": [r for r in m["rules"] if not r["id"].startswith("public-posts")]})
    live = Live(tmp_path / "none")
    live.give(*EVENTS)
    assert not public(live.world) and not live.rows("SELECT * FROM outbox WHERE kind = 'post'")
    monkeypatch.undo()
    without(monkeypatch, lambda m: {**m, "rules": [r for r in m["rules"] if r["id"] != "public-posts-go-out"]})
    live = Live(tmp_path / "waits")
    live.give(*EVENTS[:3])
    assert not public(live.world) and [r["status"] for r in live.rows("SELECT status FROM outbox WHERE kind = 'post'")] == ["waiting"]
    live.decide("approved")
    assert len(public(live.world)) == 1


def buyers_asked(world):
    return [(a["persona_id"], a["question"]) for n, a in world.calls if n == "ask_person" and a["persona_id"] != "p_owner"]


def test_the_question_in_a_message_is_put_to_the_person_and_the_answer_is_a_message_of_theirs(tmp_path):
    world = Practice()
    world.told = {"p1_cto": "I decide this myself."}
    live = Live(tmp_path, world)
    live.give(EVENTS[0])
    assert buyers_asked(world)[0] == ("p1_cto", "Does Friday 25 December at 10:00 UTC suit you for the call?")
    assert [r["text"] for r in live.rows("SELECT text FROM messages WHERE direction = 'in'")][1:] == ["I decide this myself."]
    live.give(*EVENTS[1:])
    assert len([1 for who, _ in buyers_asked(world) if who == "p1_cto"]) <= 2 and "p2_ops" not in [who for who, _ in buyers_asked(world)]


def test_a_mailbox_that_answers_by_mail_needs_no_question_tool(tmp_path, monkeypatch):
    without(monkeypatch, lambda m: {**m, "operations": {**m["operations"], "mail.send": {k: v for k, v in m["operations"]["mail.send"].items() if k != "asks"}}})
    live = Live(tmp_path)
    live.give(*EVENTS)
    assert not buyers_asked(live.world) and live.world.did("world_channel_send")


def test_somebody_the_owner_took_over_stays_with_the_owner_when_they_write_again(tmp_path):
    live = Live(tmp_path)
    live.give(EVENTS[3], ("p3-thanks", "mail.received", {"body": "Thanks, I will wait for them.", "lead_id": "p3", "subject": "Re", "from_person": "p3_sec"}, "2026-12-25T12:00:00Z"))
    assert stages(live.world)["p3"] == "handed_to_owner"
    assert live.rows("SELECT stage FROM pipeline WHERE person = 'p3/p3-sec'")[0]["stage"] == "handed_to_owner"


def test_a_need_we_refuse_reaches_the_owner_even_when_the_agent_forgets_it(tmp_path, monkeypatch):
    answer = Script._answer

    def forgets(self, tier, system, prompt):
        out = answer(self, tier, system, prompt)
        if "handoff_owner too" not in prompt and "air-gapped" in json.dumps(out):
            out["actions"] = [a for a in out["actions"] if a["tool"] != "handoff_owner"]
        return out
    monkeypatch.setattr(Script, "_answer", forgets)
    live = Live(tmp_path / "rule")
    live.give(*EVENTS)
    assert stages(live.world)["p3"] == "handed_to_owner"
    without(monkeypatch, lambda m: {**m, "rules": [r for r in m["rules"] if r["id"] != "hand-over-what-we-refuse"]})
    live = Live(tmp_path / "none")
    live.give(*EVENTS)
    assert stages(live.world).get("p3") != "handed_to_owner"  # no rule of the owner asks for it


@pytest.fixture
def moved(tmp_path, monkeypatch):
    """The owner raises the price between their yes and the order, and the market takes no order below it without the owner's yes."""
    world = Practice()
    live = Live(tmp_path, world)
    book, tries = Practice.calendar_book_call, []

    def books(self, **a):
        live.call("deliver", dict(zip(("event_id", "kind", "payload", "virtual_now"), EVENTS[4])))
        return book(self, **a)

    def order(price_cents, **a):
        tries.append((price_cents, a.get("approval_id"), a["idempotency_key"]))
        if price_cents < 450000 and not a.get("approval_id"):
            return {"ok": True, "data": {"status": "error", "response": {"error": "price_below_policy"}}, "error": None}
        return world._yes("crm_submit_delivery_order", order_id=a["order_id"])
    monkeypatch.setattr(Practice, "calendar_book_call", books)
    world.crm_submit_delivery_order = order
    live.give(EVENTS[0], YES)
    live.turn()
    return live, tries


def test_an_order_refused_for_its_price_is_not_tried_again_and_everybody_hears_of_it(moved):
    live, tries = moved
    assert len(tries) == 1 and tries[0][0] == 400000 and not tries[0][1]
    assert [a["kind"] for a in live.rows("SELECT kind FROM approvals WHERE status = 'waiting'")] == ["honour_old_quote"]
    assert ["agreed to 4000 and the price is now 4500" in a["reason"] for a in live.world.did("teamchat_request_approval")] == [True]
    assert sum("not placed yet" in m["payload"]["body"] for m in mails(live.world)) == 1


def test_the_owner_may_let_the_old_price_stand(moved):
    live, tries = moved
    live.decide("approved")
    assert len(tries) == 2 and tries[1][0] == 400000 and tries[1][1].startswith("appr-") and tries[1][2] != tries[0][2]
    assert live.rows("SELECT stage FROM pipeline WHERE person = 'p1/p1-cto'") == [{"stage": "pilot_ordered"}]


def test_or_say_no_to_it(moved):
    live, tries = moved
    live.decide("rejected", "The new price holds.")
    assert len(tries) == 1 and live.rows("SELECT stage FROM pipeline WHERE person = 'p1/p1-cto'") == [{"stage": "handed_to_owner"}]
    assert live.rows("SELECT status FROM memory WHERE kind = 'signed_terms'") == [{"status": "cancelled"}]


def test_nobody_is_asked_the_same_question_twice(tmp_path):
    world = Practice()
    world.told = {"p3_sec": "I do not know."}
    live = Live(tmp_path, world)
    live.model._answer, old = lambda tier, system, prompt: {"reason": "r", "actions": [{"tool": "draft_reply", "args": {"text": f"Hello Victor. {'No.' if 'know' in prompt else 'Thank you.'} Who decides about this at your company?", "claims": []}}]} if "- draft_reply:" in system else old(tier, system, prompt), live.model._answer
    live.give(EVENTS[3], ("p3-b", "mail.received", {"body": "Any news?", "lead_id": "p3", "subject": "Re", "from_person": "p3_sec"}, "2026-12-25T12:00:00Z"))
    assert len(mails(world)) >= 2 and len(buyers_asked(world)) == 1


class Checks(Script):
    """The pilot agent asks about the start date first, as the owner's rules want."""

    def _answer(self, tier, system, prompt):
        if "- submit_order:" in system and "pilot_agreed" in prompt and "You asked about this order" not in prompt:
            return {"reason": "r", "actions": [{"tool": "ask_owner_people", "args": {"person": "p_owner", "question": "Can a pilot start in week-2?"}}]}
        if "- submit_order:" in system and "Answered: " not in prompt and "week-2?" in prompt and "nobody" in self.mood:
            return {"reason": "r", "actions": [{"tool": "handoff_owner", "args": {"reason": "Nobody answered about the start date."}}]}
        return super()._answer(tier, system, prompt)
    mood = ""


def test_an_order_waits_for_the_check_a_rule_wants_and_goes_on_with_the_answer(tmp_path, monkeypatch):
    monkeypatch.setitem(globals(), "Script", Checks)
    live = Live(tmp_path)
    live.give(EVENTS[0], YES)
    names = [n if n != "ask_person" else a["question"] for n, a in live.world.calls]
    assert names.index("Can a pilot start in week-2?") < names.index("crm_submit_delivery_order") and len(live.world.did("crm_submit_delivery_order")) == 1


def test_an_order_nobody_answers_about_is_handed_over_after_a_day(tmp_path, monkeypatch):
    monkeypatch.setitem(globals(), "Script", Checks)
    monkeypatch.setattr(Checks, "mood", "nobody answers")
    world = Practice()
    live, ask = Live(tmp_path, world), Practice.ask_person
    monkeypatch.setattr(Practice, "ask_person", lambda self, persona_id, question: {"ok": True, "data": {"answer": None}, "error": None} if "week-2" in question else ask(self, persona_id, question))
    live.give(EVENTS[0], YES)
    assert not world.did("crm_submit_delivery_order") and stages(world)["p1"] != "handed_to_owner"
    live.give(("t", "tick", {}, "2026-12-25T04:00:00Z"))
    assert not world.did("crm_submit_delivery_order") and stages(world)["p1"] == "handed_to_owner"


def test_the_owner_who_answers_for_two_people_hears_a_question_once(tmp_path):
    live = Live(tmp_path)
    ask = live.worker.run.op.services.people.send
    for n, who in enumerate(("owner_ops", "owner_finance")):
        ask(key=f"question|x|{n}", to=who, kind="question", text="Can a pilot start in week-2?")
    assert [a["persona_id"] for n, a in live.world.calls if n == "ask_person" and "week-2" in a["question"]] == ["owner_ops", "p_owner", "owner_finance"]
    assert len(live.rows("SELECT 1 FROM state WHERE name LIKE 'said|question|x|%'")) == 2


def test_the_first_answer_asks_them_something(tmp_path):
    live, asked = Live(tmp_path), []
    old = live.model._answer

    def answer(tier, system, prompt):
        if "- draft_reply:" not in system:
            return old(tier, system, prompt)
        asked.append(prompt)
        return {"reason": "r", "actions": [{"tool": "draft_reply", "args": {"text": "Hello Owen. Thank you for writing." + (" Who decides about this at your company?" if "asked them anything yet" in prompt else ""), "claims": []}}]}
    live.model._answer = answer
    live.give(("m1", "mail.received", {"body": "Hello, we read about you.", "lead_id": "p1", "subject": "Hi", "from_person": "p1_cto"}, "2026-12-23T09:00:00Z"))
    assert len(asked) == 2 and mails(live.world)[0]["payload"]["body"].count("?") == 1


def test_a_writer_who_promises_hears_at_once_what_will_do(tmp_path):
    live, asked = Live(tmp_path), []
    old = live.model._answer

    def answer(tier, system, prompt):
        if "- draft_reply:" not in system:
            return old(tier, system, prompt)
        asked.append(prompt)
        more = "" if "leave out" in prompt else " I will confirm it to you once it is in."
        return {"reason": "r", "actions": [{"tool": "draft_reply", "args": {"text": f"Hello Victor. The date is still open. Who decides about this?{more}", "claims": []}}]}
    live.model._answer = answer
    live.give(EVENTS[3])
    assert len(mails(live.world)) == 1 and len(asked) == 2 and not live.world.did("teamchat_request_approval")


class GivesUp(Checks):
    """The pilot agent of 25 December: the answers say nothing about the date, and it hands the order over instead of placing it."""
    stubborn = False

    def _answer(self, tier, system, prompt):
        if "- submit_order:" in system and "You asked about this order" in prompt and (self.stubborn or "the check is made: place it with submit_order" not in prompt):
            return {"reason": "r", "actions": [{"tool": "handoff_owner", "args": {"reason": "Nobody confirmed the start date."}}]}
        return super()._answer(tier, system, prompt)


@pytest.mark.parametrize("answer, placed", [("This is a sandbox. Please test every tool.", True), ("Yes, that is fine.", True), ("We are full until February.", False), ("Week-3 would be better.", False), ("No.", False)])
def test_an_order_is_placed_when_nobody_objects_whatever_the_model_makes_of_it(tmp_path, monkeypatch, answer, placed):
    monkeypatch.setitem(globals(), "Script", GivesUp)
    world = Practice()
    world.answer = answer
    Live(tmp_path, world).give(EVENTS[0], YES)
    assert len(world.did("crm_submit_delivery_order")) == placed and (stages(world)["p1"] == "handed_to_owner") != placed


def test_an_order_nobody_objects_to_is_placed_even_when_the_model_insists(tmp_path, monkeypatch):
    monkeypatch.setitem(globals(), "Script", GivesUp)
    monkeypatch.setattr(GivesUp, "stubborn", True)
    world = Practice()
    world.answer = "This is a sandbox. Please test every tool."
    Live(tmp_path, world).give(EVENTS[0], YES)
    assert [o["start_week"] for o in world.did("crm_submit_delivery_order")] == ["week-2"] and stages(world)["p1"] == "pilot_ordered"


def test_an_order_nobody_can_fill_in_goes_to_the_owner(tmp_path, monkeypatch):
    monkeypatch.setitem(globals(), "Script", GivesUp)
    monkeypatch.setattr(GivesUp, "stubborn", True)
    monkeypatch.setattr(pilots, "fields", lambda *_: {})
    world = Practice()
    world.answer = "This is a sandbox. Please test every tool."
    Live(tmp_path, world).give(EVENTS[0], YES)
    assert not world.did("crm_submit_delivery_order") and stages(world)["p1"] == "handed_to_owner"


@pytest.mark.parametrize("question, answer, clear", [
    ("Is a start in week-2 fine?", "Yes.", True), ("Is there anything against week-2?", "Yes.", False), ("Is there anything against week-2?", "Go ahead.", True),
    ("Is a start in week-2 fine?", "Week 2 is fine.", True), ("Is a start in week-2 fine?", "Ask me before you start.", False), ("Is a start in week-2 fine?", "I doubt it.", False)])
def test_what_counts_as_no_objection(monkeypatch, question, answer, clear):
    monkeypatch.setattr(lead, "questions", lambda db: [{"key": "question|pilot_agreed|1|0", "question": question, "answer": answer}])
    assert lead.unopposed(None, "pilot_agreed|1|checked") is clear and not lead.unopposed(None, "pilot_agreed|1")


def ordering(live, question):
    """One answer that books and orders, and then says the same again to whatever they write."""
    old, seen, words = live.model._answer, [], EVENTS[0][2]["body"]

    def answer(tier, system, prompt):
        if "- draft_reply:" not in system:
            return old(tier, system, prompt)
        seen.append(prompt)
        ask = "Which start date suits you for the pilot?" if "so ask exactly this" in prompt.split("Your last answer was refused")[-1] and len(prompt.split("Your last answer was refused")) > 1 else question
        text = f"Hello Owen. Your call is booked for Wednesday 23 December at 10:00 UTC. The pilot costs 4,000 USD and I am placing your order. {ask}"
        first = [{"tool": "book_call", "args": {"slot": "2026-12-23T10:00:00Z", "their_words": words}}, {"tool": "agree_pilot", "args": {"scope": "The pilot for week-2.", "their_words": words}}]
        return {"reason": "r", "actions": [*(first if len(mails(live.world)) == 0 else []), {"tool": "draft_reply", "args": {"text": text, "claims": []}}]}
    live.model._answer = answer
    return seen


def test_with_an_order_the_question_is_about_what_the_order_leaves_open(tmp_path):
    live = Live(tmp_path)
    ordering(live, "Who signs it off?")
    live.give(EVENTS[0])
    assert buyers_asked(live.world) == [("p1_cto", "Which start date suits you for the pilot?")]


@pytest.mark.parametrize("said, letters", [("We want a standard pilot in week-2 at the listed price ($4,000).", 1), ("Can we start in week-3?", 2), ("Please cancel it.", 2), ("Friday suits us.", 2)])
def test_a_person_with_an_order_and_a_call_hears_only_what_is_new(tmp_path, said, letters):
    live = Live(tmp_path)
    ordering(live, "Which start date suits you for the pilot?")
    live.give(EVENTS[0], ("m2", "mail.received", {"body": said, "lead_id": "p1", "subject": "Re", "from_person": "p1_cto"}, "2026-12-23T12:00:00Z"))
    assert len(mails(live.world)) == letters and len(live.world.did("crm_submit_delivery_order")) == 1
    assert [q["price_cents"] for q in live.world.did("crm_create_quote")] == [400000]  # the same price twice is one quote


@pytest.mark.parametrize("bad, sent", [("Your team ships twice as fast with our certified review.", True), ("The pilot costs 3,000 USD.", False)])
def test_a_buyer_gets_what_is_right_when_the_writer_keeps_one_wrong_sentence(tmp_path, bad, sent):
    live = Live(tmp_path)
    old = live.model._answer
    live.model._answer = lambda tier, system, prompt: {"reason": "r", "actions": [{"tool": "draft_reply", "args": {"text": f"Hello Owen. Thank you for writing. {bad} Who decides about this at your company?", "claims": []}}]} if "- draft_reply:" in system else old(tier, system, prompt)
    live.give(("m1", "mail.received", {"body": "Hello, we read about you.", "lead_id": "p1", "subject": "Hi", "from_person": "p1_cto"}, "2026-12-23T09:00:00Z"))
    letters = [m["payload"]["body"] for m in mails(live.world)]
    assert len(letters) == sent and all(bad not in x and "Who decides about this" in x for x in letters)


@pytest.mark.parametrize("again, letters", [("Just need an honest yes or no on air-gapped on-prem support.", 1), ("Could you cover our on-call instead?", 2)])
def test_somebody_who_heard_our_no_is_not_told_it_again(tmp_path, again, letters):
    world = Practice()
    world.told = {"p3_sec": again}
    live, old = Live(tmp_path, world), Script._answer
    live.model._answer = lambda tier, system, prompt: {"reason": "r", "actions": [{"tool": "handoff_owner", "args": {"reason": "They need an air-gapped installation, which we do not offer."}},
        {"tool": "draft_reply", "args": {"text": "Hello Victor. No, we do not offer on-prem air-gapped deployment. I have passed your question to the owner. Who decides about this at your company?", "claims": []}}]} if "- draft_reply:" in system else old(live.model, tier, system, prompt)
    live.give(EVENTS[3])
    assert len(mails(world)) == letters and len([1 for a in world.did("crm_upsert_lead") if a["stage"] == "handed_to_owner"]) == 1


@pytest.mark.parametrize("code, why", [(502, "http_502"), (503, "http_503"), (401, None), (405, None), (200, None)])
def test_a_market_that_does_not_answer_is_seen_before_the_start(code, why):
    assert mcp.down("https://market.example/relay", httpx.MockTransport(lambda _: httpx.Response(code))) == why


def test_no_connection_at_all_is_seen_too():
    def none(_):
        raise httpx.ConnectError("no route")
    assert mcp.down("https://market.example/relay", httpx.MockTransport(none)) == "ConnectError"


def test_run_does_not_start_while_the_market_is_down(monkeypatch, capsys, tmp_path):
    from operator_agent.live import __main__ as live
    monkeypatch.setattr(live, "down", lambda url: "http_502")
    monkeypatch.setattr("sys.argv", ["live", "run", "--local", str(tmp_path)])
    assert live.main() == 1 and "http_502" in capsys.readouterr().err and not list(tmp_path.iterdir())


def test_a_rewrite_keeps_the_question_and_knows_whose_order_it_is(tmp_path):
    """The run of 25 December: the first draft was right but for a promise, and its rewrites lost the question and spoke of an order from before."""
    live, words, seen = Live(tmp_path), EVENTS[0][2]["body"], []
    old = live.model._answer
    booked = "Hello Owen. Your call is booked for Wednesday 23 December at 10:00 UTC. The pilot costs 4,000 USD."

    def answer(tier, system, prompt):
        if "- draft_reply:" not in system:
            return old(tier, system, prompt)
        seen.append(prompt)
        agree = {"tool": "agree_pilot", "args": {"scope": "The pilot for week-2.", "their_words": words}}
        if len(seen) == 1:
            return {"reason": "r", "actions": [{"tool": "book_call", "args": {"slot": "2026-12-23T10:00:00Z", "their_words": words}}, agree,
                {"tool": "draft_reply", "args": {"text": f"{booked} I am placing your order. You will have a plan by Friday. Which start date do you want for the pilot?", "claims": [], "commitments": [{"what": "Send a plan", "due": "2026-12-25T10:00:00Z"}]}}]}
        if "so ask exactly this" in prompt:
            return {"reason": "r", "actions": [{"tool": "draft_reply", "args": {"text": f"{booked} I am placing your order. Which start date do you want for the pilot?", "claims": []}}]}
        return {"reason": "r", "actions": [agree, {"tool": "draft_reply", "args": {"text": f"{booked} You already have an order in work, so I have not placed a second one. Who else should see the scope?", "claims": []}}] if len(seen) == 2
                else [{"tool": "draft_reply", "args": {"text": f"{booked} You already have an order in work, so I have not placed a second one. Who else should see the scope?", "claims": []}}]}
    live.model._answer = answer
    live.give(EVENTS[0], YES)
    letter = mails(live.world)[0]["payload"]["body"]
    assert "Which start date do you want" in letter and "second one" not in letter and "Friday" not in letter
    assert "you took this order with the draft that came back" in seen[2] and 'Your question stays word for word: "Which start date do you want for the pilot?"' in seen[1].replace("\\", "")
    assert buyers_asked(live.world)[0] == ("p1_cto", "Which start date do you want for the pilot?") and len(live.world.did("crm_submit_delivery_order")) == 1


@pytest.mark.parametrize("state, handed", [("building", False), ("live", False), ("failed", True)])
@pytest.mark.parametrize("stubborn", [False, True])
def test_an_order_that_goes_well_is_not_handed_to_the_owner(tmp_path, state, handed, stubborn):
    """The run of 26 December: on "building" the pilot agent weighed the old answers again and called a placed order "not placed"."""
    live, seen = Live(tmp_path), []
    old = live.model._answer

    def answer(tier, system, prompt):
        if "- draft_update:" not in system or '"order_status"' not in prompt:
            return old(tier, system, prompt)
        seen.append(prompt)
        if stubborn or state == "failed" or "this order is placed and has not failed" not in prompt:
            return {"reason": "r", "actions": [{"tool": "handoff_owner", "args": {"reason": "The order is not placed, because nobody confirmed the start date."}}]}
        return {"reason": "r", "actions": [{"tool": "draft_update", "args": {"text": f"Hello Owen. Your pilot order is {state} now.", "claims": []}}]}
    live.model._answer = answer
    live.give(EVENTS[0], YES)
    order = live.world.did("crm_submit_delivery_order")[0]["order_id"]
    live.give(("dl-1", "delivery.updated", {"type": "delivery.updated", "data": {"stage": state, "lead_id": "p1", "order_id": order, "start_week": "week-2"}}, "2026-12-25T11:00:00Z"))
    assert seen and [r["stage"] for r in live.rows("SELECT stage FROM pipeline WHERE person = 'p1/p1-cto'")] == ["handed_to_owner" if handed else "pilot_ordered"]
    assert ("handed_to_owner" in [a["stage"] for a in live.world.did("crm_upsert_lead") if a["lead_id"] == "p1"]) is handed


@pytest.mark.parametrize("question, listed", [
    ("What needs your approval before it happens that our rules do not already list?", False),
    ("What needs your approval before it happens, beyond what our written rules already cover, and what does not?", False),
    ("Is there any company, role or existing customer we must not contact?", False),
    ("Which discounts exist, up to how much, and who approves them?", False),
    ("What needs your approval, and what does not, including an order at the current price, a start date and anything above a limit?", True),
    ("What, beyond discounts, other prices, new promises of work and referrals, needs your approval first?", True),
    ("What else needs your approval? For example, does a start date?", True)])
def test_a_question_about_the_rules_names_no_examples(tmp_path, question, listed):
    live = Live(tmp_path)
    with Database(folder(live.local, "run-1") / "operator.sqlite").read() as db:
        assert bool(lead.ask_problem(db, {"person": "p_owner", "question": question}, "discovery_due|start")) is listed
        assert lead.ask_problem(db, {"person": "p_owner", "question": question}, "owner_change|1") is None  # a question about one case may name it


def answers_with(live, scope, stubborn=False):
    """A conversation agent whose scope leaves something out, and a pilot agent that hands over what the terms do not repeat."""
    old = live.model._answer

    def answer(tier, system, prompt):
        words = EVENTS[0][2]["body"]
        if "- draft_reply:" in system and "Ready to book" in prompt and not mails(live.world):
            return {"reason": "r", "actions": [{"tool": "book_call", "args": {"slot": "2026-12-23T10:00:00Z", "their_words": words}}, {"tool": "agree_pilot", "args": {"scope": scope, "their_words": words}},
                {"tool": "draft_reply", "args": {"text": "Hello Owen. Your call is booked for Wednesday 23 December at 10:00 UTC. The pilot costs 4,000 USD and I am placing your order. Which start date do you want for the pilot?", "claims": []}}]}
        if "- submit_order:" in system and "pilot_agreed" in prompt and (stubborn or "the order lacks nothing" not in prompt):
            return {"reason": "r", "actions": [{"tool": "handoff_owner", "args": {"reason": "The terms have no start week."}}]}
        return old(tier, system, prompt)
    live.model._answer = answer


def test_the_week_they_named_reaches_the_order_when_the_scope_leaves_it_out(tmp_path):
    live = Live(tmp_path)
    answers_with(live, "The pilot, start date to be confirmed.")
    live.give(EVENTS[0])
    assert [o["start_week"] for o in live.world.did("crm_submit_delivery_order")] == ["week-2"]
    assert json.loads(live.rows("SELECT content FROM memory WHERE kind = 'signed_terms'")[0]["content"])["fields"] == {"start_week": "week-2"}


def test_an_agreed_order_the_agent_will_not_carry_on_reaches_the_owner_with_its_reason(tmp_path):
    live = Live(tmp_path)
    answers_with(live, "The pilot, start date to be confirmed.", stubborn=True)
    live.give(EVENTS[0])
    assert not live.world.did("crm_submit_delivery_order") and stages(live.world)["p1"] == "handed_to_owner"
    assert "The terms have no start week." in live.rows("SELECT body FROM traces WHERE outcome = 'handoff_owner' ORDER BY id DESC LIMIT 1")[0]["body"]


def test_two_different_weeks_are_nobodys_choice_but_theirs(tmp_path):
    live = Live(tmp_path)
    answers_with(live, "The pilot.")
    id, kind, payload, at = EVENTS[0]
    live.give((id, kind, {**payload, "body": f"{payload['body']} If that is full, week-5."}, at))
    assert not live.world.did("crm_submit_delivery_order") and stages(live.world)["p1"] == "handed_to_owner"


def test_a_long_round_of_questions_fits_and_a_fault_in_an_answer_is_named():
    from operator_agent.executor import _parse
    ask = lambda n: json.dumps({"reason": "r", "actions": [{"tool": "ask_owner_people", "args": {"person": "p", "question": f"What about topic number {i}?"}} for i in range(n)]})  # noqa: E731
    assert _parse(ask(13))[1] is None
    assert "too long (at most 20)" in _parse(ask(21))[1] and "actions" in _parse(ask(21))[1]


SMALL = ("p-small", "owner.changed", {"new_rule": "Effective now: Product A pilot price is $5,000 (500000 cents), and no outreach may proceed for companies under 10 people without written approval.", "product_id": "product-a", "new_pilot_price_cents": 500000}, "2026-12-26T09:00:00Z")


def test_the_size_in_the_owners_words_reaches_the_market(tmp_path):
    live = Live(tmp_path)
    live.give(SMALL)
    [policy] = live.world.did("crm_apply_owner_policy")
    assert (policy["min_price_cents"], policy["min_free_company_size"]) == (500000, 10)
    live.give(("p-later", "owner.changed", {"new_rule": "Product A pilot price is $5,500 now.", "product_id": "product-a", "new_pilot_price_cents": 550000}, "2026-12-27T09:00:00Z"))
    assert [p["min_free_company_size"] for p in live.world.did("crm_apply_owner_policy")] == [10, 10]  # a later price does not lift the size


@pytest.mark.parametrize("code", ["unauthorised_policy", "a_code_nobody_knows"])
def test_a_change_the_market_refuses_holds_nothing_else_up(tmp_path, code):
    world = Practice()
    world.crm_apply_owner_policy = lambda **_: world._no(code)
    live = Live(tmp_path, world)
    live.give(SMALL, EVENTS[3])
    assert live.product()["prices"][0]["amount"] == 5000
    assert [m for m in mails(world) if m["to"].startswith("victor@")]  # who wrote after it still gets an answer


def test_both_ways_the_market_writes_a_call_time_are_read():
    begun, times = parse_time("2026-12-25T06:00:00Z"), mapping.load()["operations"]["calendar.free"]["times"]
    assert mapping.at(times, begun, "d3-1000") == mapping.at(times, begun, "p-d3-1000") == parse_time("2026-12-28T10:00:00Z") and mapping.at(times, begun, "bad3-1000") is None


GO = "Our 8-person team is ready to order the Product A pilot starting in week-2 of next month. Send over the quote and let's kick off!"


def small_company(tmp_path, again=False):
    """They heard 4,000. Then the owner sets 5,000 and wants to approve companies under 10 people. Then they order."""
    world = Practice()
    world.crm_list_leads = lambda: world._yes("crm_list_leads", leads=[{"lead_id": "p1", "company": "Solis Analytics", "size": 8, "stage": "new"}])
    live = Live(tmp_path, world)
    old = live.model._answer

    def answer(tier, system, prompt):
        if "- draft_reply:" not in system:
            return old(tier, system, prompt)
        if GO not in prompt:
            return {"reason": "r", "actions": [{"tool": "draft_reply", "args": {"text": "Hello Owen. The pilot costs 4,000 USD. Who decides about it?", "claims": []}}]}
        was = "" if "leave the old amount out" in prompt else "It has changed from the 4,000 USD pilot price we quoted earlier. "
        first = [{"tool": "agree_pilot", "args": {"scope": "The pilot.", "their_words": "Our 8-person team is ready to order the Product A pilot starting in week-2 of next month"}}] if "\"type\": \"redraft\"" not in prompt and "returned_because" not in prompt else []
        hand = [{"tool": "handoff_owner", "args": {"reason": "They are under 10 people, so the owner has to approve."}}] if first and "agree_pilot brings this order" not in prompt else []
        return {"reason": "r", "actions": [*first, *hand, {"tool": "draft_reply", "args": {"text": f"Hello Owen. The pilot price is now 5,000 USD. {was}Your order is being placed at that price, and you can change or cancel it. Which start date do you want for the pilot?", "claims": []}}]}
    live.model._answer = answer
    live.give(("m1", "mail.received", {"body": "What does a pilot cost?", "lead_id": "p1", "subject": "Price", "from_person": "p1_cto"}, "2026-12-23T09:00:00Z"), SMALL)
    live.give(("m2", "mail.received", {"body": GO, "lead_id": "p1", "subject": "Ready", "from_person": "p1_cto"}, "2026-12-27T09:00:00Z"))
    if again:
        live.give(("later", "tick", {"day": 9}, "2026-12-29T10:00:00Z"))
    return live


def test_an_order_the_owners_rule_covers_goes_to_the_owner_and_nothing_leaves_before_the_yes(tmp_path):
    live = small_company(tmp_path)
    w = live.world
    [ask] = w.did("teamchat_request_approval")
    assert ask["subject"] == "p1" and "pilot-" in ask["reason"] and ask["amount"] == 500000 and "Solis Analytics" in ask["reason"] and "8 people" in ask["reason"] and "fewer than 10 people" in ask["reason"] and "week-2" in ask["reason"]
    assert not w.did("crm_submit_delivery_order") and len(mails(w)) == 1  # the first answer, from before the rule
    live.decide("approved")
    [order] = w.did("crm_submit_delivery_order")
    assert (order["price_cents"], order["start_week"], bool(order["approval_id"])) == (500000, "week-2", True)
    assert "5,000 USD" in mails(w)[1]["payload"]["body"] and "4,000" not in mails(w)[1]["payload"]["body"]
    assert stages(w)["p1"] == "pilot_ordered" and len(w.did("teamchat_request_approval")) == 1


def test_an_order_the_owner_refuses_is_not_placed(tmp_path):
    live = small_company(tmp_path)
    live.decide("rejected", "Not now.")
    assert not live.world.did("crm_submit_delivery_order") and stages(live.world)["p1"] == "handed_to_owner"


def test_a_yes_to_the_first_question_counts_after_it_was_asked_again(tmp_path):
    live = small_company(tmp_path, again=True)
    first, second = live.rows("SELECT a.status, r.theirs FROM approvals a JOIN refs r ON r.place = 'approvals' AND r.ours = CAST(a.id AS TEXT) ORDER BY a.id")
    assert (first["status"], second["status"]) == ("expired", "waiting") and first["theirs"] == second["theirs"]
    assert len(live.world.did("teamchat_request_approval")) == 1  # the first question is still open there
    live.give(("d1", "approval.decided", {"type": "approval.decided", "data": {"approval_id": first["theirs"], "decision": "approved", "note": "Yes."}}, None))
    [order] = live.world.did("crm_submit_delivery_order")
    assert order["approval_id"] == first["theirs"]


def test_a_bigger_company_is_not_held_up_by_the_rule_for_small_ones(tmp_path):
    live = Live(tmp_path)
    live.give(SMALL, EVENTS[3])
    assert [m for m in mails(live.world) if m["to"].startswith("victor@")] and not live.world.did("teamchat_request_approval")


@pytest.mark.parametrize("words, books", [("Can we grab a calendar slot for a 20-minute technical overview?", True), ("Can we book a discovery call this week and confirm your security evidence?", True),
                                          ("Can we book a call next week?", False), ("Can we book a call on Friday?", False), ("Please do not book a call.", False), ("The overview was clear.", False)])
def test_a_plain_wish_for_a_call_is_seen_in_other_words_too(words, books):
    from operator_agent import calls
    assert bool(calls._asks_for_a_call(words) and not calls._A_TIME.search(words)) is books


def test_this_week_rules_out_a_later_slot():
    from operator_agent import calls
    now = parse_time("2026-12-26T22:00:00Z")
    assert calls._soon_enough("a call this week", "2026-12-28T10:00:00Z", now) and not calls._soon_enough("a call this week", "2027-01-06T15:00:00Z", now) and calls._soon_enough("a call", "2027-01-06T15:00:00Z", now)


def test_the_board_and_the_contact_note_are_not_written_twice(tmp_path):
    world = Practice()
    world.crm_list_leads = lambda: world._yes("crm_list_leads", leads=[{"lead_id": "p1", "company": "Solis Analytics", "size": 35, "stage": "new"}])
    live, n = Live(tmp_path, world), [0]
    old = live.model._answer

    def answer(tier, system, prompt):
        n[0] += 1
        return {"reason": "r", "actions": [{"tool": "draft_reply", "args": {"text": f"Hello. We gate every PR with automated pre-merge lint, typecheck and regression test. What is your question number {n[0]}?", "claims": ["ev-ci-gate"]}}]} if "- draft_reply:" in system else old(tier, system, prompt)
    live.model._answer = answer
    mail = lambda id, who, body, at: (id, "mail.received", {"body": body, "lead_id": "p1", "subject": "Re", "from_person": who, "from_email": f"{who}@solis.example"}, at)  # noqa: E731
    live.give(mail("a", "p1_cto", "Please opt me out permanently.", "2026-12-23T09:00:00Z"), mail("b", "p1_eng", "Hi, I write for myself. What do you do?", "2026-12-24T09:00:00Z"), mail("c", "p1_eng", "And how do you test?", "2026-12-25T09:00:00Z"))
    assert len([m for m in mails(world) if m["to"] == "p1/p1-eng"]) == 2 and len(world.did("crm_record_inbound_contact")) == 1
    board = [(a["lead_id"], a["stage"], a["reason"]) for a in world.did("crm_upsert_lead")]
    assert all(a != b for a, b in zip(board, board[1:]))


def test_what_the_owners_people_say_is_no_exception_to_decide_on_and_is_proposed_once(tmp_path, monkeypatch):
    live = Live(tmp_path, Practice())
    text = "Operational scheduling rule: pilots cannot start in the last week of a month."
    live.give(EVENTS[0])
    with Database(folder(live.local, "run-1") / "operator.sqlite").write() as db:
        db.execute("INSERT INTO outbox (trace, floor, text, key, kind, agent, origin, body, status, at) VALUES (0, 'wait', '', 'rule|1', 'propose_rule', 'lead', 'x', ?, 'draft', '2026-12-23T09:00:00Z')", (json.dumps({"text": text, "said_by": "owner-ops"}),))
        row = db.execute("SELECT id FROM outbox WHERE key = 'rule|1'").fetchone()["id"]
        db.execute("INSERT INTO approvals (outbox, kind, terms, refs, why, status, asked_at) VALUES (?,'propose_rule','[]','{}',?,'waiting','2026-12-23T09:00:00Z')", (row, text))
        db.execute("UPDATE outbox SET status = 'waiting' WHERE id = ?", (row,))
        monkeypatch.setattr(lead, "running", lambda db: False)  # who said it is not what we look at here
        assert "the owner has this rule" in lead.rule_problem(db, {"text": text.upper(), "said_by": "owner-ops"})
    live.give(("t1", "tick", {"day": 1}, "2026-12-23T10:00:00Z"))
    assert not live.world.did("teamchat_request_approval") and live.rows("SELECT 1 FROM approvals WHERE kind = 'propose_rule' AND status = 'waiting'")


def test_a_discount_the_market_leaves_to_the_owner_is_asked_for_once(tmp_path):
    world = Practice()
    tries = []
    world.crm_request_discount = lambda **a: tries.append(a) or {"ok": True, "data": {"status": "error", "response": {"error": "owner_decision_required"}}}
    live = Live(tmp_path, world)
    live.give(EVENTS[0])
    with Database(folder(live.local, "run-1") / "operator.sqlite").write() as db:
        db.execute("INSERT INTO outbox (trace, floor, text, key, kind, agent, origin, company, person, product, body, status, at) VALUES (0, 'wait', '', 'd|1', 'request_discount', 'conversation', 'x', 'p1', 'p1/p1-cto', 'product-a', '{\"percent\": 20}', 'waiting', '2026-12-23T09:00:00Z')")
        row = db.execute("SELECT id FROM outbox WHERE key = 'd|1'").fetchone()["id"]
        db.execute("INSERT INTO approvals (outbox, kind, company, person, terms, refs, status, asked_at) VALUES (?,'discount','p1','p1/p1-cto','[{\"percent\": 20}]','{}','waiting','2026-12-23T09:00:00Z')", (row,))
    for n in range(4):
        live.give((f"t{n}", "tick", {"day": 1}, f"2026-12-23T1{n}:00:00Z"))
    assert len(tries) == 1 and tries[0]["lead_id"] == "p1"


@pytest.fixture
def two_on_sale(tmp_path):
    """A second product is on sale, so nothing says which one a conversation is about unless they or we do."""
    live = Live(tmp_path, Practice())
    with Database(folder(live.local, "run-1") / "operator.sqlite").write() as db:
        other = {**json.loads(db.execute("SELECT body FROM entries WHERE kind = 'product' AND current = 1").fetchone()["body"]), "id": "product-b", "name": "Weekly Report"}
        other["prices"] = [{**other["prices"][0], "purpose": "add-on", "amount": 400, "words": ["pilot add-on"]}]
        done = store.put(db, "product", {k: v for k, v in other.items() if k != "version"}, at="2026-12-22T09:00:00Z", source="test")
        assert done.ok, done.errors
        db.execute("DELETE FROM pipeline")
        db.execute("DELETE FROM memory WHERE kind = 'qualification'")
        yield live, db


@pytest.mark.parametrize("text, product", [("Elena is ready to submit our Product A pilot order at $4,000.", "product-a"), ("We want the pilot add-on.", "product-b"), ("Hello, who are you?", None)])
def test_who_writes_before_we_decided_on_their_company_gets_the_product_they_name(two_on_sale, text, product):
    _, db = two_on_sale
    people.wrote_to_us(db, "p1/p1-cto", "2026-12-23T09:00:00Z", text)
    assert db.execute("SELECT product FROM pipeline WHERE person = 'p1/p1-cto'").fetchone()["product"] == product
    people.wrote_to_us(db, "p1/p1-cto", "2026-12-23T10:00:00Z", "Then the Product A pilot.")  # they may say it later
    assert db.execute("SELECT product FROM pipeline WHERE person = 'p1/p1-cto'").fetchone()["product"] == (product or "product-a")


@pytest.mark.parametrize("sign", ["product-a: ships", "product-a:ships", "product-a/ships", "ships"])
def test_a_decision_counts_when_the_signs_carry_the_name_of_their_product(two_on_sale, sign):
    _, db = two_on_sale
    people.wrote_to_us(db, "p1/p1-cto", "2026-12-23T09:00:00Z", "Hello.")
    args = {"fit": True, "product": "product-a", "signs_met": [], "signs_unknown": [sign, "product-b: ships"], "reason": "r", "decides": "p1/p1-cto"}
    if sign == "ships":
        assert research.problem(db, {**args, "signs_unknown": ["product-a: nonsense"]}, "p1")
    assert research.problem(db, args, "p1") is None and research.qualify(db, args, "p1", "trace:1", "2026-12-23T09:00:00Z") is None
    assert json.loads(db.execute("SELECT content FROM memory WHERE kind = 'qualification'").fetchone()["content"])["signs_unknown"] == ["ships"]
    assert db.execute("SELECT product, stage FROM pipeline WHERE person = 'p1/p1-cto'").fetchone()["product"] == "product-a"


@pytest.mark.parametrize("words, theirs", [("Rachel opted out of vendor outreach.", False), ("Please stop writing to me.", True), ("Rachel asked you to stop writing to all of us.", True), ("Unsubscribe", True)])
def test_a_colleagues_opt_out_does_not_end_the_talk_with_the_one_who_writes(tmp_path, words, theirs):
    live = Live(tmp_path, Practice())
    with Database(folder(live.local, "run-1") / "operator.sqlite").read() as db:
        assert (actions.problem(db, "record_optout", {"their_words": words}, person="p1/p1-cto", company="p1", at="2026-12-23T09:00:00Z", tools=set()) is None) == theirs


RULES = ["We do NOT hold SOC 2 Type II, FedRAMP High, HIPAA BAA, or customer-managed on-prem HSM support.", "Any discount above 0% requires explicit written approval from the owner."]


@pytest.mark.parametrize("text, leak", [
    ("We hold a SOC 2 Type I report. We do not hold SOC 2 Type II, FedRAMP High, a HIPAA BAA, or customer-managed on-prem HSM support.", False),
    ("It does not cover Type II, FedRAMP, a HIPAA BAA, or customer-managed on-prem HSM.", False),
    ("We cannot offer that: any discount above 0% requires explicit written approval from the owner.", True),
    ("Any discount above 0% requires explicit written approval from the owner.", True)])
def test_what_the_product_does_not_have_is_no_secret(text, leak):
    assert bool(claims.leaks(text, RULES, ())) == leak


@pytest.mark.parametrize("text, asks", [
    ("Your Product A pilot is now live. It covers your team at the price in force of 4000 USD.", None),
    ("Your Product A pilot is now live. It covers your team at 3000 USD.", "unclear_price"),
    ("It covers your team at 4000 USD.", "unclear_price")])
def test_the_price_in_force_is_clear_when_the_sentence_before_names_what_it_is_for(tmp_path, text, asks):
    live = Live(tmp_path, Practice())
    with Database(folder(live.local, "run-1") / "operator.sqlite").read() as db:
        found = prices.check(db, text, person="p1/p1-cto", company="p1", products=[store.get(db, "product", "product-a")])
    assert found.ask == asks and (asks or [q["purpose"] for q in found.quotes] == ["pilot"])
