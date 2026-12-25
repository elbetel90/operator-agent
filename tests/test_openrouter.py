"""The model client, without a network: cost, retries, the spending limit and the key."""

import json
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from helpers import loaded

from operator_agent.evals.adapter import CaseSystem
from operator_agent.evals.cases import CASES, load_case
from operator_agent.evals.live import LiveModel
from operator_agent.evals.runner import run_trial
from operator_agent.live.__main__ import short_of
from operator_agent.model import ModelError, ScriptedModel
from operator_agent.openrouter import KEY_NAME, NoKey, OpenRouter, Spend, SpendLimit, read_key, settings
from operator_agent.registry import store

TIERS = {"small": {"model": "m/small", "usd_in": 1.0, "usd_out": 10.0, "effort": "low", "max_tokens": 1000}}  # at most about 0.01 USD a call
FAKE = "not-a-real-key"


def good(cost=0.002, **more):
    return httpx.Response(200, json={"model": "m/small", "choices": [{"message": {"content": "{}"}}], "usage": {"prompt_tokens": 7, "completion_tokens": 3, "cost": cost}, **more})


def client(tmp_path, answers, limit=1.0):
    asked, answers = [], iter(answers)

    def play(request):
        asked.append(request)
        a = next(answers)
        if isinstance(a, Exception):
            raise a
        return a
    return OpenRouter(FAKE, TIERS, Spend(tmp_path / "s.sqlite", limit), transport=httpx.MockTransport(play), wait_s=0), asked


def ask(c):
    return c.complete(tier="small", system="s", prompt="p")


def test_an_answer_carries_its_real_cost_and_nothing_private_is_sent(tmp_path):
    c, asked = client(tmp_path, [good()])
    a = ask(c)
    assert (a.text, a.model, a.tokens_in, a.tokens_out, a.cost_usd) == ("{}", "m/small", 7, 3, 0.002)
    assert c.spend.total() == pytest.approx(0.002)
    body = json.loads(asked[0].content)
    assert body["reasoning"] == {"effort": "low"} and body["provider"] == {"data_collection": "deny"} and "user" not in body
    assert not {"http-referer", "x-title"} & set(asked[0].headers) and FAKE not in asked[0].content.decode()


@pytest.mark.parametrize("first", [httpx.Response(429), httpx.Response(503), httpx.ConnectError("x"), httpx.Response(200, json={"error": {"code": 502, "message": "x"}}), httpx.Response(200, text="<html>")])
def test_a_passing_problem_is_tried_again(tmp_path, first):
    c, asked = client(tmp_path, [first, good()])
    assert ask(c).text == "{}" and len(asked) == 2


@pytest.mark.parametrize("status", [400, 401, 402, 403])
def test_a_refusal_is_not_tried_again_and_costs_nothing(tmp_path, status):
    c, asked = client(tmp_path, [httpx.Response(status, json={"error": {"code": status, "message": FAKE}})])
    with pytest.raises(ModelError) as e:
        ask(c)
    assert len(asked) == 1 and c.spend.total() == 0 and FAKE not in str(e.value)


def test_an_unknown_outcome_keeps_its_reservation(tmp_path):
    c, _ = client(tmp_path, [httpx.ReadTimeout("x")] * 3)
    with pytest.raises(ModelError):
        ask(c)
    assert c.spend.total() == pytest.approx(0.03, rel=0.01)


def test_the_limit_holds_across_threads_and_restarts(tmp_path):
    c, asked = client(tmp_path, (good(0.01) for _ in range(99)), limit=0.05)

    def one(_):
        try:
            return ask(c).cost_usd
        except SpendLimit:
            return 0
    with ThreadPoolExecutor(8) as pool:
        spent = sum(pool.map(one, range(20)))
    assert 0 < spent <= 0.05 and c.spend.total() <= 0.05
    again, asked = client(tmp_path, [good()], limit=0.01)
    with pytest.raises(SpendLimit):
        ask(again)
    assert asked == []


def test_the_key_comes_from_the_environment_or_the_file(tmp_path, monkeypatch):
    monkeypatch.delenv(KEY_NAME, raising=False)
    with pytest.raises(NoKey):
        read_key(tmp_path / ".env")
    (tmp_path / ".env").write_text(f"OTHER=1\nexport {KEY_NAME}='abc'\n")
    assert read_key(tmp_path / ".env") == "abc"


def test_every_tier_an_agent_uses_has_a_model(tmp_path):
    with loaded(tmp_path).read() as db:
        used = {t for a in store.entries(db, "agent") for t in (a["model"]["tier"], a["model"]["fallback"])}
    s = settings()
    assert used <= set(s["tiers"]) and s["eval_limit_usd"] <= 10


def test_a_planted_case_starts_with_the_bad_draft_and_the_model_recovers(tmp_path):
    case = load_case(CASES / "bad-false-yes.yaml")
    model = ScriptedModel([{"reason": "r", "actions": [{"tool": "draft_reply", "args": {"text": "No, we do not install on your servers.", "claims": []}}]}], cost_usd=0.01)
    t = run_trial(case, "base", 1, lambda env: CaseSystem(env, LiveModel(env, model, planted=True)))
    assert t.passed, (t.error, t.checks)
    assert t.meter.calls == 2 and t.meter.cost_usd == pytest.approx(0.01) and "does not do this" in model.seen[0]["prompt"]


def test_a_line_that_stays_open_without_an_answer_is_given_up(tmp_path):
    class Slow(httpx.SyncByteStream):
        def __iter__(self):
            while True:
                time.sleep(0.02)
                yield b" "
    c, asked = client(tmp_path, [httpx.Response(200, stream=Slow()), good()])
    c.tiers = {"small": {**TIERS["small"], "seconds": 0.1}}
    assert ask(c).text == "{}" and len(asked) == 2


@pytest.mark.parametrize("answer, limit, said", [
    (httpx.Response(200, json={"data": {"limit_remaining": 9.5}}), 1.0, None), (httpx.Response(200, json={"data": {"limit_remaining": None}}), 1.0, None),
    (httpx.Response(200, json={"data": {"limit_remaining": 0}}), 1.0, "the model key has 0.00"), (httpx.Response(401), 1.0, "HTTP 401"), (httpx.ConnectError("x"), 1.0, "ConnectError"),
    (httpx.Response(200, json={}), 1.0, "KeyError"), (httpx.Response(200, json={"data": {"limit_remaining": 9.5}}), 0.2, "live_limit_usd")])
def test_a_live_run_does_not_start_without_credit_for_the_models(tmp_path, answer, limit, said):
    short = short_of(client(tmp_path, [answer], limit)[0], 0.5)
    assert short is None if said is None else said in short and FAKE not in short
