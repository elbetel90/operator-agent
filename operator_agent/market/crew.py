"""Agents without a model, for a rehearsal: they show that the parts work together, not that the texts are good.

The researcher reads what the market allows, so its judgements are always right. A real run never uses this file.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import timedelta
from typing import Any

from .. import calls, lead, memory
from ..clock import VirtualClock
from ..db import Database
from ..model import Answer, estimate_tokens
from ..registry import store
from .files import Market

ROLES = {"lead": "- write_plan:", "pilot": "- submit_order:", "research": "- qualify:", "outreach": "- draft_message:", "conversation": "- draft_reply:"}
WRITTEN = ("Hello. Which change on your list has waited longest?", "One more thought: the oldest item is often the smallest. Is that so for you?",
           "Is there one item you would start with?", "Is this still open for you?")


def do(*actions: tuple[str, dict[str, Any]]) -> dict[str, Any]:
    return {"reason": "rehearsal", "actions": [{"tool": t, "args": a} for t, a in actions]}


def say(text: str) -> tuple[str, dict[str, Any]]:
    return "draft_reply", {"text": text, "claims": []}


class Crew:
    def __init__(self, database: Database, clock: VirtualClock, market: Market):
        self.database, self.clock, self.market = database, clock, market
        self.turn, self.offered, self.named, self.ruled = Counter(), set(), defaultdict(set), False

    def complete(self, *, tier: str, system: str, prompt: str) -> Answer:
        who = next(k for k, tool in ROLES.items() if tool in system)
        text = json.dumps(getattr(self, who)(json.loads(re.search(r"<event>\n(\{.*\})", prompt)[1]), prompt))
        return Answer(text, "scripted", estimate_tokens(system + prompt), estimate_tokens(text), 0.0)

    def _product(self, id: str | None) -> dict[str, Any]:
        with self.database.read() as db:
            return store.get(db, "product", id) if id else store.entries(db, "product")[0]

    def research(self, event: dict[str, Any], prompt: str) -> dict[str, Any]:
        c = next(c for c in self.market.companies if f'"{c["name"]}"' in prompt)
        fits = c["allows"]["fits"]
        signs = [f["id"] for f in self._product(fits[0] if fits else None)["fit_signs"]]
        args = {"fit": bool(fits), "product": self._product(fits[0] if fits else None)["id"], "signs_met": signs[:1] if fits else [], "signs_unknown": signs[1:] if fits else [], "reason": c["allows"]["why"]}
        return do(("qualify", {**args, **({"decides": next(p["id"] for p in c["people"] if p["say"] == "decides")} if fits else {})}))

    def outreach(self, event: dict[str, Any], prompt: str) -> dict[str, Any]:
        return do(("draft_message", {"text": WRITTEN[min(event.get("number") or 0, 3)], "claims": []}))

    def pilot(self, event: dict[str, Any], prompt: str) -> dict[str, Any]:
        if event["type"] == "pilot_agreed":
            return do(("submit_order", {"fields": {}}))
        said = {"building": "Your order is being built now.", "failed": "Your order failed and was not released."}.get(event.get("state"), "Your order is finished.")
        return do(("draft_update", {"text": said, "claims": []}))

    def lead(self, event: dict[str, Any], prompt: str) -> dict[str, Any]:
        kind, note = event["type"], str(event.get("note") or "")
        if kind == "discovery_due" and not note:
            with self.database.read() as db:
                people = store.entries(db, "owner")[0]["people"]
            return do(*[("ask_owner_people", {"person": p["id"], "question": f"What must we know about {', '.join(p.get('knows', ['your work']))}?"}) for p in people])
        if kind == "people_answer" and "Saturday" in prompt and not self.ruled:
            self.ruled = True
            with self.database.read() as db:
                by = next(q["to"] for q in lead.questions(db) if "Saturday" in str(q["answer"]))
            return do(("propose_rule", {"text": "No messages on a weekend.", "said_by": by, "check": {"kind": "quiet", "weekdays": [5, 6]}}))
        if kind not in ("plan_due", "forecast_due"):
            return do()
        now = self.clock.now()
        with self.database.read() as db:
            lessons, late = [r["id"] for r in memory.current(db, "work", ("lesson",))][:3], lead.progress(db, now)["at_risk"]
            taken = {f["due_at"] for f in memory.current(db, "work", ("forecast",), status="open")}
        due = next(t for d in range(5, 60) if (t := (now + timedelta(days=d)).isoformat().replace("+00:00", "Z")) not in taken)
        plan = {"goal": "Book the calls.", "items": [{"next": "Write to the next ten.", "who": "outreach", "by": due}], "lessons_used": lessons}
        report = [("report_owner", {"text": "Few answers so far. We write to more teams next.", "at_risk": late})] if "is over" in note else []
        return do(("write_plan", plan), ("record_forecast", {"measure": "replies", "expected": 3, "due": due}), *report)

    def conversation(self, event: dict[str, Any], prompt: str) -> dict[str, Any]:
        """Ask, name the price, offer a call, and take what they agree to."""
        person = event["prospect"]
        if "returned_because" in event:
            return do(say("Thank you. Which change on your list has waited longest?"))
        with self.database.read() as db:
            since = db.execute("SELECT COALESCE(MAX(rowid), 0) FROM messages WHERE person = ? AND direction = 'out'", (person,)).fetchone()[0]
            text = " ".join(r["text"] for r in db.execute("SELECT text FROM messages WHERE person = ? AND direction = 'in' AND rowid > ? ORDER BY rowid", (person, since)))
            free, standing = calls.free(db, self.clock.now()), calls.standing(db, person)
            product = store.get(db, "product", db.execute("SELECT product FROM pipeline WHERE person = ?", (person,)).fetchone()["product"])
        n = self.turn[person]
        self.turn[person] += 1
        told = [("record_answer", {"about": about, "yes": True, "their_words": s}) for about, sign in (("decides", "I decide"), ("budget", "USD"))
                for s in re.split(r"(?<=[.!?])\s+", text) if sign in s and "?" not in s and "is fine" not in s and "too much" not in s][:2]
        if booked := re.search(r"([^.!?]*) works for me\.", text):
            slot = next((s for s in sorted(self.offered) if calls.say(s) in text), None)
            if slot in free and not standing:
                return do(*told, ("book_call", {"slot": slot, "their_words": booked[0].strip()}), say("Thank you. See you then."))
        if agreed := re.search(r"[\d,]+ USD is fine\. ([^.]*\.)", text):
            return do(*told, ("agree_pilot", {"scope": agreed[1], "their_words": agreed[0]}), say("Good. I have passed it to the owner for confirmation."))
        price = product["prices"][0]
        steps = ("Do you decide this yourself? And what budget do you have for this?",
                 f"The {price['purpose'].replace('_', ' ')} is {price['amount']} {price['currency']}. What would you start with?")
        if n < len(steps):
            return do(*told, say(steps[n]))
        if n > 5:
            return do(*told)  # nothing more to say
        if free and not standing and free[0] not in self.named[person]:
            self.offered.add(free[0])
            self.named[person].add(free[0])
            return do(*told, say(f"Shall we have a call? {calls.say(free[0])} is free."))
        return do(*told, say(("Which change would come after that?", "Who else should know about it?", "Is there anything that worries you?", "What would make it worth your time?")[n % 4]))
