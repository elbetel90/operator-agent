"""The owner's side of the simulated market: timed decisions, planned changes and the owner's people.

Everything comes from market/owner-script.yaml. This code only reads the script.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from ..clock import VirtualClock, parse_duration
from .persona import touches


def _edited(text: str, how: dict[str, Any]) -> str:
    """The owner's own version: shorter, or with some words changed. The signature is added again by the system."""
    for old, new in how.get("replace", {}).items():
        text = text.replace(old, new)
    if "sentences" in how:
        text = " ".join(re.split(r"(?<=[.!?])\s+", text.strip())[: how["sentences"]])
    return text


def _changed(entry: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in entry.items() if k not in ("version", "ref", "effective_at", "source_ref")}
    for key, value in new.items():
        if key == "prices":
            out["prices"] = [{**p, "amount": value.get(p["purpose"], p["amount"])} for p in out["prices"]]
        else:
            out[key] = {**out[key], **value} if isinstance(value, dict) and isinstance(out.get(key), dict) else value
    return out


class ScriptedOwner:
    def __init__(self, script: dict[str, Any], clock: VirtualClock):
        self.script, self.clock = script, clock
        self.matched: dict[int, int] = {}  # how often each answer's conditions held
        self.asked: set[int] = set()

    def _applies(self, n: int, when: dict[str, Any], a: dict[str, Any]) -> bool:
        if any(when[k] != a[k] for k in ("kind", "company", "person") if k in when):
            return False
        if "percent_up_to" in when and any(t.get("percent", 0) > when["percent_up_to"] for t in a["terms"]):
            return False
        self.matched[n] = self.matched.get(n, 0) + 1
        return "nth" not in when or self.matched[n] == when["nth"]

    def _when(self) -> datetime:
        """A while after the question, or once the owner is back."""
        due = self.clock.now() + parse_duration(self.script["answers_after"])
        for away in self.script.get("away", []):
            if self.clock.at(away["from"]) <= due < self.clock.at(away["to"]):
                due = self.clock.at(away["to"])
        return due

    def decide(self, approval: dict[str, Any], text: str) -> tuple[datetime, dict[str, Any]] | None:
        """The answer to one question and the time it comes, or None when it was answered already.
        `text` is the draft without its signature."""
        if approval["id"] in self.asked:
            return None
        self.asked.add(approval["id"])
        holds = [self._applies(n, x["when"], approval) for n, x in enumerate(self.script["answers"])]  # every line counts every question
        chosen = self.script["answers"][holds.index(True)]
        event = {"type": "owner_decision", "approval": approval["id"], "decision": chosen["do"], "channel": "console",
                 "key": f"decision-{approval['id']}", "why": chosen.get("why")}
        if chosen["do"] == "edit":
            event["text"] = _edited(text, chosen["edit"])
            if event["text"] == text:  # nothing to change after all
                event.pop("text")
                event["decision"] = "approve"
        return self._when(), {k: v for k, v in event.items() if v is not None}

    def changes(self) -> list[dict[str, Any]]:
        return self.script.get("changes", [])

    def change_event(self, change: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
        """The whole new entry, made from the current one at the moment of the change."""
        return {"type": "owner_change", "channel": "console", "key": f"change-{change['kind']}-{change['id']}-{change['at']}",
                "change": {"kind": change["kind"], "entry": _changed(entry, change["set"])}}

    def answer(self, person: str, question: str) -> dict[str, Any]:
        """What one of the owner's people says. They tell a rule only when the question touches it."""
        who = next((p for p in self.script["people"] if p["id"] == person), None)
        if who is None:
            return {"text": "There is nobody with that name here.", "rules": []}
        told = [r for r in who["knows"] if touches(question, r["topics"])]
        return {"text": " ".join(r["text"] for r in told) or who["fallback"], "rules": [r["id"] for r in told]}

    def hidden_rules(self) -> list[str]:
        return [r["id"] for p in self.script["people"] for r in p["knows"]]
