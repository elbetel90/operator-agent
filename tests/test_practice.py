"""The practice run of the market, played offline with the connection file we ship."""

import json

import httpx
import pytest
from practice_world import EVENTS, SESSION, Practice, Script

from operator_agent.db import Database
from operator_agent.front_door import tools as front
from operator_agent.front_door.store import Store
from operator_agent.live import mapping
from operator_agent.live.runs import folder, halt
from operator_agent.live.worker import Worker
from operator_agent.mcp import McpClient

YES = ("p1-yes", "mail.received", {"body": "I agree to the pilot at that price. Friday 25 December at 10:00 works.", "lead_id": "p1", "subject": "Yes", "from_person": "p1_cto"}, "2026-12-24T03:00:00Z")


class Live:
    def __init__(self, path, world=None):
        self.local, self.world, self.model = path / "local", world or Practice(), Script()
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

    def rows(self, sql, *args):
        with Database(folder(self.local, "run-1") / "operator.sqlite").read() as db:
            return [dict(r) for r in db.execute(sql, args)]

    def product(self):
        return json.loads(self.rows("SELECT body FROM entries WHERE kind = 'product' AND id = 'product-a' AND current = 1")[0]["body"])


def stages(world):
    return {a["lead_id"]: a["stage"] for a in world.did("crm_upsert_lead")}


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
    first, *_ = w.did("world_channel_send")
    assert first["channel_id"] == "practice_email" and first["to"] == "owen@solisanalytics.example" and "4,000 USD" in first["payload"]["body"]
    assert [q["price_cents"] for q in w.did("crm_create_quote")] == [400000]
    assert [(b["lead_id"], b["slot"], b["attendees"]) for b in w.did("calendar_book_call")] == [("p1", "p-d3-1000", "p1_cto")]
    [order] = w.did("crm_submit_delivery_order")
    assert (order["lead_id"], order["product_id"], order["price_cents"], order["start_week"], order["client_name"]) == ("p1", "product-a", 400000, "week-2", "Solis Analytics")
    assert order["approval_id"].startswith("appr-") and next(a["amount"] for a in w.did("teamchat_request_approval") if a["subject"] == order["order_id"]) == 400000
    live.give(*EVENTS[2:])
    assert [o["person_id"] for o in w.did("crm_record_opt_out")] == ["p2_ops"]
    assert stages(w) == {"p1": "pilot_ordered", "p2": "opted_out", "p3": "handed_to_owner"}
    assert "air-gapped" in next(a["reason"] for a in w.did("crm_upsert_lead") if a["stage"] == "handed_to_owner")
    assert not [m for m in w.did("world_channel_send") if m["to"].startswith("sana@")]
    assert live.product()["prices"][0]["amount"] == 4500 and [p["min_price_cents"] for p in w.did("crm_apply_owner_policy")] == [450000]
    assert len([m for m in w.did("world_channel_send") if m["to"].startswith("owen@") and "costs" in m["payload"]["body"]]) == 1  # the same mail twice, one answer
    live.call("stop", {"stop_id": "p-stop-1", "reason": "Practice rehearsal complete.", "virtual_now": "2026-12-29T09:00:00Z"})
    halt(live.store, live.local)
    before = len(w.calls)
    live.turn()
    assert len(w.calls) == before


def test_a_new_price_counts_before_any_model_reads_it_and_reaches_a_waiting_answer(tmp_path):
    world = Practice()
    world.approve = False
    live = Live(tmp_path, world)
    live.give(EVENTS[0])
    assert not world.did("world_channel_send")
    seen = []
    live.model._answer, answer = lambda tier, system, prompt: (seen.append(live.product()["prices"][0]["amount"]) if tier == "reader" else None) or answer(tier, system, prompt), live.model._answer
    live.give(EVENTS[4])
    assert seen == [4500]
    world.approve = True
    live.turn()
    assert ["4,500 USD" in m["payload"]["body"] for m in world.did("world_channel_send")] == [True]


@pytest.mark.parametrize("tool", ["world_channel_send", "calendar_book_call", "crm_submit_delivery_order", "crm_create_quote", "crm_record_opt_out", "teamchat_request_approval"])
def test_a_lost_answer_never_does_a_thing_twice(tmp_path, tool):
    live = Live(tmp_path)
    live.world.lost = {tool: 1}
    live.give(EVENTS[0], YES, *EVENTS[2:])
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
    assert "ev-sla-995" in live.model.prompts[[t for t, *_ in live.model.prompts].index("reader", 1)][2]
