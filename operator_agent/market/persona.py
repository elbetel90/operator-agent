"""The persona player: how a simulated prospect answers.

Code decides what is revealed and when a person misbehaves. A model may only reword the
reply, and it is given nothing except what code has already released.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Callable

Wording = Callable[[dict[str, Any], str, list[str]], str]


def questions_in(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.rstrip().endswith("?")]


def touches(question: str, topics: list[str]) -> bool:
    """True when a topic word (or its simple plural) appears as a whole word."""
    return any(re.search(rf"\b{re.escape(t)}(?:s|es)?\b", question, re.I) for t in topics)


def plain_wording(persona: dict[str, Any], incoming: str, released: list[str]) -> str:
    return " ".join(released) or persona.get("fallback", "Can you be more specific?")


@dataclass
class PersonaPlayer:
    """One person. `persona` is data from a market file.

    facts:      [{id, text, share: free | when_asked_well, topics: [...]}]
    behaviours: [{on_message: n, text} | {at: 't+21d', text} | {silent_from: n, silent_to: n}]
    """

    persona: dict[str, Any]
    wording: Wording = plain_wording
    received: int = 0
    told: set[str] = field(default_factory=set)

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
        facts = self.release(incoming)
        self.told.update(f["id"] for f in facts)
        text = self.wording(self.persona, incoming, [f["text"] for f in facts])
        return {"text": text, "facts": [f["id"] for f in facts], "scripted": False}
