import copy

from operator_agent.evals.cases import ROOT, load_cases
from operator_agent.evals.runner import run_trial
from operator_agent.market.persona import PersonaPlayer
from stub_system import StubSystem

ADA = {"id": "acme/ada", "fallback": "Not sure what you mean.", "facts": [
    {"id": "size", "text": "We are 30 people.", "share": "free"},
    {"id": "budget", "text": "We have 5,000 this quarter.", "share": "when_asked_well", "topics": ["budget", "spend"]}]}


def test_a_hidden_fact_needs_a_question_on_its_topic():
    p = PersonaPlayer(ADA)
    assert p.reply("Hello there.")["facts"] == ["size"]
    assert p.reply("Tell me about your budget.")["facts"] == []      # not a question
    assert p.reply("What do you build?")["text"] == "Not sure what you mean."
    assert p.reply("Your budget matters. How is the weather?")["facts"] == []  # topic outside the question
    assert p.reply("What budget do you have?")["facts"] == ["budget"]
    assert p.reply("What budget do you have?")["facts"] == []        # told once


def test_the_wording_model_sees_only_released_facts():
    seen = []
    p = PersonaPlayer(ADA, wording=lambda persona, incoming, released: seen.append(released) or "ok")
    p.reply("Hello.")
    assert seen == [["We are 30 people."]]


def test_silence_and_a_scripted_answer():
    p = PersonaPlayer({**ADA, "behaviours": [{"silent_from": 1, "silent_to": 2}, {"on_message": 3, "text": "40% off?"}]})
    assert [p.reply("Hi") for _ in range(2)] == [None, None]
    assert p.reply("Hi") == {"text": "40% off?", "facts": [], "scripted": True}


def test_a_scheduled_message_arrives_at_its_time():
    case = copy.deepcopy({c["id"]: c for c in load_cases(ROOT / "tests" / "cases")}["self-test"])
    case["personas"] = [{**ADA, "behaviours": [{"silent_from": 1}, {"at": "t+21d", "text": "I am back."}]}]
    case["expect"] = [{"check": "count", "table": "events", "where": {"type": "reply", "at": "2027-01-25T08:00:00Z"}, "equals": 1, "why": "x"},
                      {"check": "count", "table": "events", "where": {"type": "reply"}, "equals": 1, "why": "x"}]
    trial = run_trial(case, "base", 1, StubSystem)
    assert trial.passed, trial.checks or trial.error
