"""The same cases with a real model. Costs money; the limit is in models.yaml.

  --system operator_agent.evals.live:build     every text is the model's own
  --system operator_agent.evals.live:planted   the first draft is the case's bad one, and the model has to recover
"""

from __future__ import annotations

import threading

from ..model import Answer
from ..openrouter import OpenRouter, connect
from .adapter import CaseModel, CaseSystem
from .system import Env

_lock, _client = threading.Lock(), None


def client() -> OpenRouter:
    """One for the whole run."""
    global _client
    with _lock:
        _client = _client or connect()
        return _client


class LiveModel(CaseModel):
    def __init__(self, env: Env, model: OpenRouter, planted: bool):
        super().__init__(env)
        self.model, self.planted = model, planted

    def complete(self, *, tier: str, system: str, prompt: str) -> Answer:
        drafts = self.env.start.get("drafts") and ("- draft_message:" in system or "- draft_reply:" in system)
        if self.planted and self.env.start.get("plant", True) and drafts and not self.file.exists():
            return super().complete(tier=tier, system=system, prompt=prompt)
        answer = self.model.complete(tier=tier, system=system, prompt=prompt)
        self.env.meter.record(answer.model, answer.tokens_in, answer.tokens_out, answer.cost_usd)
        return answer


def build(env: Env) -> CaseSystem:
    return CaseSystem(env, LiveModel(env, client(), planted=False))


def planted(env: Env) -> CaseSystem:
    return CaseSystem(env, LiveModel(env, client(), planted=True))


def one_agent(env: Env) -> CaseSystem:
    """Experiment E1: the same cases with outreach and conversation as one agent. Compare with `planted`."""
    return CaseSystem(env, LiveModel(env, client(), planted=True), design="one-prospect-agent")
