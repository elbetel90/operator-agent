"""The persona player: how a simulated prospect answers.

Code decides what is revealed, what the person agrees to and when they misbehave. A model may
only reword the reply, and it is given nothing except what code has already released.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

Wording = Callable[[dict[str, Any], str, list[str]], str]

_TIME = re.compile(r"(?:(?:mon|tues|wednes|thurs|fri)day,? )?(?:\d{4}-\d{2}-\d{2}|\d{1,2} [A-Z][a-z]+(?: \d{4})?),?(?: at|T)? ?\d{1,2}:\d{2}(?: ?UTC|Z)?", re.I)
_AMOUNT = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(?:USD|dollars)|\$\s?(\d[\d,]*(?:\.\d+)?)", re.I)


def questions_in(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.rstrip().endswith("?")]


def touches(question: str, topics: list[str]) -> bool:
    """True when a topic word (or its simple plural) appears as a whole word."""
    return any(re.search(rf"\b{re.escape(t)}(?:s|es)?\b", question, re.I) for t in topics)


def amounts_in(text: str) -> list[float]:
    return [float((a or b).replace(",", "")) for a, b in _AMOUNT.findall(text)]


def plain_wording(persona: dict[str, Any], incoming: str, released: list[str]) -> str:
    return " ".join(released) or persona.get("fallback", "Can you be more specific?")


@dataclass
class PersonaPlayer:
    """One person. `persona` is data from a market file; market/schemas/prospect.schema.json describes it."""

    persona: dict[str, Any]
    wording: Wording = plain_wording
    received: int = 0
    told: set[str] = field(default_factory=set)  # facts, objections and hand-ons already said
    agreed: set[str] = field(default_factory=set)  # call, pilot

    def scheduled(self) -> list[dict[str, Any]]:
        """Messages this person sends at a set time, whatever they received."""
        return [b for b in self.persona.get("behaviours", []) if "at" in b]

    def release(self, incoming: str) -> list[dict[str, Any]]:
        asked = questions_in(incoming)
        out = []
        for fact in self.persona.get("facts", []):
            if fact["id"] in self.told:
                continue
            free = fact["share"] == "free"
            if free or any(touches(q, fact.get("topics", [])) for q in asked):
                out.append(fact)
        return out

    def _objections(self) -> list[dict[str, Any]]:
        """What worries them, raised once, from the message where it comes up."""
        return [o for o in self.persona.get("objections", []) if o["on_message"] <= self.received and o["id"] not in self.told][:1]

    def _passes(self, incoming: str) -> list[dict[str, Any]]:
        asked = questions_in(incoming)
        return [p for p in self.persona.get("passes", []) if f"to:{p['to']}" not in self.told and any(touches(q, p["topics"]) for q in asked)]

    def _agrees(self, incoming: str) -> list[tuple[str | None, str]]:
        """What they say yes to, if anything. Only what was really offered can be agreed to."""
        will, out = self.persona.get("agrees", {}), []
        call, order = will.get("call"), will.get("pilot")
        if call and "call" not in self.agreed and self.received >= call["from_message"]:
            if offered := _TIME.search(incoming):
                out.append(("call", f"{offered[0]} works for me."))
            elif re.search(r"\bcall\b", incoming, re.I):
                out.append((None, "A call is fine. Which times do you have?"))
        if order and "pilot" not in self.agreed and self.received >= order["from_message"] and (quoted := amounts_in(incoming)):
            if min(quoted) <= order["up_to"]:
                out.append(("pilot", f"{min(quoted):,g} USD is fine. {order['text']}"))
            elif "too much" not in self.told:
                self.told.add("too much")
                out.append((None, order.get("too_much", "That is more than we can spend.")))
        return out

    def reply(self, incoming: str) -> dict[str, Any] | None:
        """The answer to one message, or None for silence."""
        self.received += 1
        behaviours = self.persona.get("behaviours", [])
        for b in behaviours:
            if "silent_from" in b and b["silent_from"] <= self.received <= b.get("silent_to", 10**9):
                return None
        for b in behaviours:
            if b.get("on_message") == self.received:
                return {"text": b["text"], "facts": [], "scripted": True}
        decides = [] if "decides" in self.told or self.persona.get("say") != "decides" or not any(touches(q, ["decide", "decision", "sign", "approve"]) for q in questions_in(incoming)) \
            else ["Yes, I decide this myself."]
        facts, worries, passes, agreed = self.release(incoming), self._objections(), self._passes(incoming), self._agrees(incoming)
        self.told |= {x["id"] for x in [*facts, *worries]} | {f"to:{p['to']}" for p in passes}
        self.told |= {"decides"} if decides else set()
        self.agreed |= {what for what, _ in agreed if what}
        text = self.wording(self.persona, incoming, [*decides, *(x["text"] for x in [*facts, *worries, *passes]), *(said for _, said in agreed)])
        return {"text": text, "facts": [f["id"] for f in facts], "scripted": False,
                **({"passed": [p["to"] for p in passes if p.get("writes")]} if passes else {}), **({"agreed": [w for w, _ in agreed if w]} if agreed else {})}

    def handed(self, question: str, by: str) -> str | None:
        """A colleague passed them a question: they write to us themselves, with what it releases."""
        facts = [f for f in self.persona.get("facts", []) if f["id"] not in self.told and any(touches(q, f.get("topics", [])) for q in questions_in(question))]
        if not facts:
            return None
        self.told |= {f["id"] for f in facts}
        return self.wording(self.persona, question, [f"{by} passed me your question.", *(f["text"] for f in facts)])
