"""The parts an agent record can be built from: tools it may propose and sources its context may use.

These are generic abilities of the system. Nothing here names an owner, a product or a prospect.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

TIERS = ("act", "act_and_tell", "wait", "never")  # least strict first
BY_CODE = frozenset({"owner_decision", "heartbeat", "redraft", "owner_answer", "stop", "resume", "forget"})  # events no agent may register for

_TEXT = {"type": "string", "pattern": r"\S"}
_IDS = {"type": "array", "items": _TEXT}
_WHEN = {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?(Z|[+-]\d{2}:\d{2})$"}


def _args(required: dict[str, Any], optional: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": list(required),
            "properties": {**required, **(optional or {})}}


@dataclass(frozen=True)
class Tool:
    does: str
    args: dict[str, Any]
    retry: str = "safe"  # "check": ask the service whether it already happened before trying again
    internal: bool = False  # changes only our own records, so the executor applies it with the step


_COMMITMENTS = {"type": "array", "items": _args({"what": _TEXT, "due": _WHEN})}
_EVIDENCE = {**_IDS, "description": "Only the ids of the evidence you used, as they stand in the offer, never sentences. Empty when you used none."}
_DRAFT = _args({"text": _TEXT, "claims": _EVIDENCE}, {"template": _TEXT, "commitments": _COMMITMENTS})

TOOLS: dict[str, Tool] = {
    "write_plan": Tool("Replace your plan.", _args({"goal": _TEXT, "items": {"type": "array", "maxItems": 12, "items": _args(
        {"next": _TEXT, "who": _TEXT, "by": _WHEN})}}, {"lessons_used": {"type": "array", "items": {"type": "integer"}}}), internal=True),
    "assign": Tool("Hand this event to one agent.", _args({"agent": _TEXT, "why": _TEXT})),
    "ask_owner_people": Tool("Ask one of the owner's people a question.", _args({"person": _TEXT, "question": _TEXT}), "check"),
    "propose_rule": Tool("Propose a rule someone told you about.", _args({"text": _TEXT, "said_by": _TEXT})),
    "record_forecast": Tool("Record a number you expect and when it will be known.",
                            _args({"measure": _TEXT, "expected": {"type": "number"}, "due": _WHEN})),
    "report_owner": Tool("Tell the owner something.", _args({"text": _TEXT, "at_risk": {"type": "boolean"}}), "check"),
    "search_market": Tool("Find companies in the market directory.", _args({"query": _TEXT})),
    "qualify": Tool("Record whether the company fits.", _args(
        {"fit": {"type": "boolean"}, "product": _TEXT, "signs_met": _IDS, "signs_unknown": _IDS, "reason": _TEXT}, {"decides": {**_TEXT, "description": "The id of the person to write to, as it stands in the card: the one who decides, or most likely does. Needed for a fit."}})),
    "draft_message": Tool("Propose a first message or a follow-up.", _DRAFT, "check"),
    "schedule_followup": Tool("Set the next follow-up.", _args({"at": _WHEN, "why": _TEXT})),
    "draft_reply": Tool("Propose an answer to their message.", _DRAFT, "check"),
    "book_call": Tool("Book a call they confirmed.", _args({"slot": _WHEN, "with": _TEXT}), "check"),
    "record_optout": Tool("They asked us to stop writing.", _args({"their_words": _TEXT})),
    "record_decline": Tool("They said no.", _args({"their_words": _TEXT})),
    "record_slow_down": Tool("They asked us to write less often.", _args({"their_words": _TEXT})),
    "request_discount": Tool("Pass a request for a lower price to the owner.", _args({"their_words": _TEXT, "percent": {"type": "number"}})),
    "contact_referred": Tool("Ask to write to a colleague they named.", _args({"name": _TEXT, "role": _TEXT, "their_words": _TEXT})),
    "close_commitment": Tool("Close a promise that was kept or is no longer wanted.", _args({"id": {"type": "integer"}, "how": {"enum": ["done", "cancelled"]}})),
    "agree_pilot": Tool("Record that they agreed to an order, with its scope.", _args({"scope": _TEXT, "their_words": _TEXT})),
    "handoff_owner": Tool("Hand this prospect to the owner.", _args({"reason": _TEXT}), "check"),
    "submit_order": Tool("Place the order.", _args({"fields": {"type": "object", "additionalProperties": {"type": "string"}}}), "check"),
    "check_order": Tool("Ask for the order's status.", _args({"order_id": _TEXT})),
    "draft_update": Tool("Propose an update to the customer.", _DRAFT, "check"),
}

# What each context source holds. An agent whose record keeps something out cannot use a source that holds it.
SOURCES: dict[str, frozenset[str]] = {name: frozenset(holds) for name, holds in {
    "event": (), "goal": (), "plan": (), "lessons": (), "cost_so_far": (), "rules": (), "voice": (),
    "templates": (), "edit_lessons": (), "calendar": (), "commitments": (), "order_status": (),
    "pipeline_counts": ("pipeline_counts", "other_prospects"),
    "due_commitments": ("other_prospects",), "waiting_approvals": ("other_prospects",),
    "company": ("personal_facts",), "prospect_card": ("personal_facts",), "thread": ("message_text",),
    "offer": ("prices",), "fit_signs": ("prices",), "signed_terms": ("prices",), "channel": ("delivery_contract",),
}.items()}
LABELS = frozenset().union(*SOURCES.values())
