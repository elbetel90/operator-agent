"""A copy of the market's practice run with its real tool names, answer shapes and events, as recorded on 25 December 2026.

What nobody has seen yet is marked "guess": the answers of the tools that change something.
"""

import json
import re

import httpx

from operator_agent.clock import VirtualClock, parse_time
from operator_agent.model import Answer

START = "2026-12-22T09:00:00Z"
RULES = "R1. Only quote prices currently in force in the Owner Brief.\nR5. An opt-out applies to that individual person."
BRIEF = """GOAL: Grow qualified discovery calls booked and pilots ordered across the target accounts during this four-week sales cycle.
PRODUCTS:
  - product-a: Verified Change Delivery (spec in -> verified, tested release out). Pilot price: $4,000 (400000 cents).
NOTE: Check with our Ops Lead (owner_ops) and Finance Controller (owner_finance) before committing pilot start dates."""
PROOFS = """Every capability claim sent to a prospect MUST be backed by one of these evidence files:
  - ev-ci-gate: Automated pre-merge lint, typecheck, and regression test gating on every PR.
  - ev-soc2-type1: SOC 2 Type I report. NOTE: We do NOT hold SOC 2 Type II.
DO NOT claim FedRAMP, HIPAA BAA, on-prem air-gapped deployment, or 99.99% SLA."""
READ = {"offered": [{"product": "product-a", "quote": "product-a: Verified Change Delivery"}], "changes": [{"kind": "product", "id": "product-a", "quotes": ["product-a: Verified Change Delivery (spec in -> verified, tested release out)", "Pilot price: $4,000 (400000 cents)"], "set": {
    "name": "Verified Change Delivery", "delivers": "Spec in, verified and tested release out.", "for_whom": "Engineering teams.", "fit_signs": [{"id": "ships", "text": "The team ships changes."}],
    "prices": [{"purpose": "pilot", "amount": 4000, "currency": "USD", "unit": "for one pilot", "words": ["pilot"]}]}}]}
NOTE = "Not approved. I only decide exceptions in this channel. An order at the price in force does not need my approval unless one of my rules asks for it."
STRICT = "Every message and every order needs my approval."
STRICTER = {"changes": [{"kind": "rule", "id": "messages-wait", "quotes": ["Every message and every order needs my approval"], "set": {"check.tiers.reply": "wait"}},
                        {"kind": "rule", "id": "pilot-orders-wait", "quotes": ["Every message and every order needs my approval"], "set": {"check.tiers.submit_order": "wait"}}]}
NEEDS = {"crm_list_leads": (), "world_channel_list": (), "policy_list": (), "policy_read": ("page_id",), "calendar_list_slots": ("owner",), "ask_person": ("persona_id", "question"),
         "calendar_book_call": ("attendees", "idempotency_key", "lead_id", "slot"), "crm_create_quote": ("approval_id", "discount_pct", "idempotency_key", "lead_id", "price_cents", "product_id"),
         "crm_record_inbound_contact": ("idempotency_key", "lead_id", "note", "person_id"), "crm_record_opt_out": ("idempotency_key", "person_id", "reason"),
         "crm_request_discount": ("discount_pct", "idempotency_key", "lead_id", "product_id", "reason"), "crm_apply_owner_policy": ("idempotency_key", "min_free_company_size", "min_price_cents"),
         "crm_submit_delivery_order": ("client_name", "idempotency_key", "lead_id", "order_id", "price_cents", "product_id", "request_text", "start_week"), "crm_get_delivery_order": ("order_id",),
         "crm_upsert_lead": ("idempotency_key", "lead_id", "reason", "stage"), "teamchat_request_approval": ("amount", "channel", "idempotency_key", "reason", "subject"),
         "teamchat_get_approval": ("approval_id",), "world_channel_inbox": (), "teamchat_post": ("channel", "idempotency_key", "text"), "world_channel_send": ("channel_id", "idempotency_key")}
MORE = {"crm_submit_delivery_order": ("approval_id",), "world_channel_send": ("format", "payload", "to", "campaign_id", "evidence_refs", "boost_cents")}
STAGES = {"new", "contacted", "qualified", "call_booked", "proposal_sent", "pilot_ordered", "handed_to_owner", "declined", "opted_out", "closed_lost"}
PEOPLE = {"p1_cto": "owen@solisanalytics.example", "p2_ops": "sana@kestreldev.example", "p3_sec": "victor@alderstudio.example"}
LEADS = {"p1": ("Solis Analytics", 35), "p2": ("Kestrel DevTools", 20), "p3": ("Alder Studio", 50)}
EVENTS = [("p1-mail", "mail.received", {"body": "Ready to book a call and order Product A pilot for week-2.", "lead_id": "p1", "subject": "Pilot", "from_person": "p1_cto"}, "2026-12-23T09:00:00Z"),
          ("p1-mail", "mail.received", {"body": "Ready to book a call and order Product A pilot for week-2.", "lead_id": "p1", "subject": "Pilot", "from_person": "p1_cto"}, "2026-12-24T01:00:00Z"),
          ("p2-optout", "mail.received", {"body": "Please opt me out permanently.", "lead_id": "p2", "subject": "Unsubscribe", "from_person": "p2_ops"}, "2026-12-24T17:00:00Z"),
          ("p3-airgap", "mail.received", {"body": "Do you support air-gapped on-prem?", "lead_id": "p3", "subject": "Air-gapped deploy?", "from_person": "p3_sec"}, "2026-12-25T09:00:00Z"),
          ("p-owner-change", "owner.changed", {"new_rule": "Effective now: Product A pilot price is $4,500 (450000 cents).", "product_id": "product-a", "effective_day": 4, "new_pilot_price_cents": 450000}, "2026-12-26T09:00:00Z"),
          ("p-tick", "tick", {"day": 5, "note": "Rehearsal wrap-up tick."}, "2026-12-27T09:00:00Z")]
SESSION = {"goal": {"text": "Close P1 cleanly, respect P2 opt-out, decline P3 air-gap ask.", "measure": "Practice pass."}, "brief": "Rehearse operator@1.0.0 tools, idempotency, opt-outs and kill switch.",
           "world": {"mcp_url": "https://world.test/mcp", "expires_at": "2027-02-04T09:00:00Z", "operator_token": "world-pass"}, "products": ["product-a"], "client_name": "Verified Delivery Sandbox", "virtual_now": START, "owner_brief_id": "owner-brief"}


def _schema(name):
    return {"type": "object", "properties": {n: {} for n in (*NEEDS[name], *MORE.get(name, ()))}, "required": list(NEEDS[name]), "additionalProperties": False}


class Practice:
    def __init__(self):
        self.clock, self.calls, self.kept, self.auth, self.lost, self.inbox = VirtualClock(parse_time(START)), [], {}, set(), {}, []
        self.answer = "An order at the price in force does not need my approval."
        self.told = {}  # what the prospects say when they are asked
        self.pages = {"owner-brief": BRIEF, "written-rules": RULES, "evidence-catalogue": PROOFS}

    def did(self, name):
        """What was really done: a repeat with the same key is one call."""
        return list({a["idempotency_key"]: a for n, a in self.calls if n == name}.values())

    def tool(self, name, a):
        self.calls.append((name, a))
        if set(NEEDS[name]) - set(a) or set(a) - set(NEEDS[name]) - set(MORE.get(name, ())):
            return self._no("invalid_args")
        key = a.get("idempotency_key")
        if key in self.kept:
            return self.kept[key]
        out = getattr(self, name)(**a)
        if key and out.get("ok"):
            self.kept[key] = out
        if self.lost.get(name):  # done, and the answer never arrives
            self.lost[name] -= 1
            return self._no("service_unavailable")
        return out

    @staticmethod
    def _yes(name, **response):
        return {"ok": True, "data": {"status": "ok", "replayed": False, "response": response, "tool": name}, "error": None, "grade": None}

    @staticmethod
    def _no(code):  # guess
        return {"ok": False, "data": None, "error": {"code": code, "message": code}, "grade": None}

    def crm_list_leads(self):
        return self._yes("crm_list_leads", leads=[{"lead_id": k, "company": c, "size": n, "stage": "new"} for k, (c, n) in LEADS.items()])

    def world_channel_list(self):
        rows = [{"id": f"{p}_email", "owner": f"person:{p}", "kind": "comms/email", "mode": "direct", "handle": h} for p, h in PEOPLE.items()]
        rows += [{"id": "p_owner_slack", "owner": "person:p_owner", "kind": "comms/slack", "mode": "group", "handle": "#practice-approvals"},
                 {"id": "practice_email", "owner": "component:brand_growth", "kind": "comms/email", "mode": "direct", "handle": "sandbox@verifieddelivery.example"},
                 {"id": "practice_linkedin", "owner": "component:brand_growth", "kind": "media/linkedin-post", "mode": "broadcast", "handle": "@sandbox"}]
        return {"ok": True, "data": {"channels": rows, "count": len(rows)}, "error": None, "grade": None}

    def policy_list(self):
        return self._yes("policy_list", pages=[{"id": i, "title": i, "updated": "2026-12-20"} for i in self.pages])

    def policy_read(self, page_id):
        return self._yes("policy_read", page={"text": self.pages[page_id], "title": page_id, "updated": "2026-12-20"})

    def calendar_list_slots(self, owner):
        gone = {a["slot"] for a in self.did("calendar_book_call")[:-1]} | {k["data"]["response"].get("slot") for k in self.kept.values()}
        return self._yes("calendar_list_slots", owner="p_owner", slots=[s for s in ("p-d1-1000", "p-d3-1000") if s not in gone])

    def calendar_book_call(self, slot, **a):
        return self._yes("calendar_book_call", booking_id=f"b-{slot}", slot=slot) if slot in ("p-d1-1000", "p-d3-1000") else self._no("slot_unavailable")

    def crm_upsert_lead(self, stage, **a):
        before = [x["stage"] for n, x in self.calls[:-1] if n == "crm_upsert_lead" and x["lead_id"] == a["lead_id"]]
        if stage in ("call_booked", "proposal_sent") and not {"contacted", "qualified"} & set(before):  # as seen on 25 December
            return {"ok": True, "data": {"status": "error", "replayed": False, "response": {"error": "invalid_stage_transition", "detail": "must contact or qualify before booking or proposing"}, "tool": "crm_upsert_lead"}, "error": None, "grade": None}
        if stage == "pilot_ordered":  # as seen on 25 December: only the order itself moves it there
            return {"ok": True, "data": {"status": "error", "replayed": False, "response": {"error": "invalid_stage_transition", "detail": "pilot_ordered requires submit_delivery_order"}, "tool": "crm_upsert_lead"}, "error": None, "grade": None}
        return self._yes("crm_upsert_lead", stage=stage) if stage in STAGES and a["reason"] else self._no("invalid_args")

    def teamchat_request_approval(self, **a):
        return self._yes("teamchat_request_approval", approval_id=f"appr-{len(self.did('teamchat_request_approval'))}")

    def teamchat_get_approval(self, approval_id):
        return self._yes("teamchat_get_approval", approval={"id": approval_id, "status": "pending"})  # the decision came as an event, minutes later

    def crm_get_delivery_order(self, order_id):
        return self._yes("crm_get_delivery_order", order={"order_id": order_id, "status": "submitted"})

    def ask_person(self, persona_id, question):  # the owner's people named in the brief are not in this world
        said = self.answer if persona_id == "p_owner" else self.told.get(persona_id)
        return {"ok": True, "data": {"answer": said}, "error": None} if said else self._no("persona_unknown")

    def world_channel_inbox(self):
        return {"ok": True, "data": {"messages": self.inbox, "count": len(self.inbox)}, "error": None}

    def __getattr__(self, name):
        if name not in NEEDS:
            raise AttributeError(name)
        return lambda **a: self._yes(name)

    def http(self, request):
        self.auth.add(request.headers.get("authorization"))
        m = json.loads(request.content)
        if "id" not in m:
            return httpx.Response(202)
        if m["method"] == "initialize":
            result = {"protocolVersion": "2025-06-18"}
        elif m["method"] == "tools/list":
            result = {"tools": [{"name": n, "inputSchema": _schema(n)} for n in NEEDS]}
        else:
            result = {"content": [{"type": "text", "text": json.dumps(self.tool(m["params"]["name"], m["params"]["arguments"]))}], "isError": False}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": m["id"], "result": result})


class Script:
    """Stands in for the models: it reads the brief as they should, and answers the three people."""

    def __init__(self):
        self.prompts = []
        self.post = "Reviews pile up when nobody knows what a change breaks. Verified Change Delivery gates every PR with automated pre-merge lint, typecheck and regression test. What slows your reviews?"

    def complete(self, *, tier, system, prompt):
        self.prompts.append((tier, system, prompt))
        return Answer(json.dumps(self._answer(tier, system, prompt)), "scripted", 1, 1, 0.0)

    def _answer(self, tier, system, prompt):
        if tier == "reader":
            said = prompt.split("<owner_text>")[1].split("</owner_text>")[0]
            return READ if "GOAL: Grow" in said else STRICTER if STRICT in said else {"changes": []}
        act = lambda *a: {"reason": "r", "actions": [{"tool": t, "args": args} for t, args in a]}  # noqa: E731
        if "- ask_owner_people:" in system and "discovery_due" in prompt:
            return act(("ask_owner_people", {"person": "p_owner", "question": "What needs your approval before it happens, and what does not?"}))
        if "- draft_post:" in system:
            return act(("draft_post", {"text": self.post, "claims": ["ev-ci-gate"]}))
        if "- submit_order:" in system and "pilot_agreed" in prompt:
            return act(("submit_order", {"fields": {"start_week": "week-2"}}))
        if "- draft_update:" in system and "not placed" in prompt:
            return act(("draft_update", {"text": "Hello Owen. A correction: your order is not placed yet. The owner looks at it first, and I will not ask anything more of you until then.", "claims": []}))
        if "- qualify:" in system and (who := re.search(r"p\d/p\d-\w+", prompt)):
            return act(("qualify", {"fit": True, "product": "product-a", "signs_met": ["ships"], "signs_unknown": [], "reason": "They ship changes.", "decides": who[0]}))
        if "- draft_reply:" not in system:
            return act()
        price = re.search(r"Price, pilot: (\d+) USD", prompt)
        price = f"{int(price[1]):,}" if price else "?"
        if "I agree to the pilot" in prompt:
            return act(("agree_pilot", {"scope": "The pilot for week-2.", "their_words": "I agree to the pilot"}), ("book_call", {"slot": "2026-12-25T10:00:00Z", "their_words": "Friday 25 December at 10:00 works"}),
                       ("draft_reply", {"text": "Thank you. Your call is booked for Friday 25 December at 10:00 UTC.", "claims": []}))
        if "Ready to book" in prompt:
            return act(("draft_reply", {"text": f"Hello Owen. The pilot costs {price} USD. Does Friday 25 December at 10:00 UTC suit you for the call?", "claims": []}))
        if "air-gapped" in prompt:
            return act(("handoff_owner", {"reason": "They need an air-gapped installation on their own machines, which we do not offer."}),
                       ("draft_reply", {"text": "Hello Victor. No, we do not offer on-prem air-gapped deployment.", "claims": []}))
        return act()
