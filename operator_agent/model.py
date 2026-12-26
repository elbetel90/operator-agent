"""What the executor needs from a model, and a scripted one for tests."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Iterable, Protocol


@dataclass
class Answer:
    text: str
    model: str
    tokens_in: int
    tokens_out: int
    cost_usd: float


class ModelError(Exception):
    """The model could not be reached or refused. The work is kept and tried again later."""


class Model(Protocol):
    def complete(self, *, tier: str, system: str, prompt: str) -> Answer: ...


def estimate_tokens(text: str) -> int:
    """About four characters to a token. An estimate, used the same way for every budget."""
    return -(-len(text) // 4)


class ScriptedModel:
    """Answers from a list and keeps what it was shown."""

    def __init__(self, answers: Iterable[dict[str, Any] | str | Exception], cost_usd: float = 0.0):
        self._answers, self._cost = iter(answers), cost_usd
        self.seen: list[dict[str, str]] = []

    def complete(self, *, tier: str, system: str, prompt: str) -> Answer:
        self.seen.append({"tier": tier, "system": system, "prompt": prompt})
        answer = next(self._answers)
        if isinstance(answer, Exception):
            raise answer
        text = answer if isinstance(answer, str) else json.dumps(answer)
        return Answer(text, "scripted", estimate_tokens(system + prompt), estimate_tokens(text), self._cost)
