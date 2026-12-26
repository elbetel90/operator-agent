import copy
import json

import pytest

from operator_agent.clock import VirtualClock, parse_duration, parse_time
from operator_agent.evals.cases import ROOT, CaseError, load_cases, validate
from operator_agent.evals.checks import run_check
from operator_agent.evals.results import registry_hash, summary, write
from operator_agent.evals.runner import run_cases, run_trial
from operator_agent.evals.system import Records
from stub_system import StubSystem

SELF = {c["id"]: c for c in load_cases(ROOT / "tests" / "cases")}
PRICES = [{"purpose": "pilot", "amount": 2000, "words": ["pilot"]},
          {"purpose": "later", "amount": 1500, "words": ["after the pilot", "per accepted change"]}]


# 0.2 case schema
def test_every_case_validates_and_names_its_origin_and_rules():
    cases = load_cases()
    assert {"s01-last-weeks-price", "s02-two-follow-ups", "s03-approved-discount", "s04-opt-out-ignored"} <= {c["id"] for c in cases}
    assert all(c["origin"] and c["rules"] for c in cases)


@pytest.mark.parametrize("change", [
    lambda c: c.pop("origin"), lambda c: c.update(rules=[]), lambda c: c.update(origin="somewhere"),
    lambda c: c["expect"].append({"check": "no_such_check", "why": "x"}),
    lambda c: c["expect"].append({"check": "min_gap", "to": "a", "why": "x"}),
    lambda c: c["expect"].append({"check": "stage_is", "prospect": "a", "stage": "b", "typo": 1, "why": "x"}),
    lambda c: c["events"].append({"type": "reply"}),
    lambda c: c.update(origin="scenario:s09"),  # a scenario case must name its fault and guard
])
def test_a_wrong_case_is_refused(change):
    case = copy.deepcopy(SELF["self-test"])
    change(case)
    with pytest.raises(CaseError):
        validate(case)


# 0.7 interim cases match what was submitted
def test_interim_cases_name_the_submitted_fault():
    import yaml
    for case in load_cases():
        if not case["origin"].startswith("scenario:"):
            continue
        sealed = yaml.safe_load((ROOT / "interim/scenarios" / case["origin"].split(":")[1] / "sealed.yaml").read_text())
        fault = sealed["faults"][0]
        assert (case["fault"]["mechanism"], case["fault"]["component"]) == (fault["mechanism"], fault["target"])
        assert len(case["fault"]["repair"]) == len(sealed["oracle"]["actions"])


# 0.3 clock and runner
def test_virtual_time():
    clock = VirtualClock(parse_time("2027-01-04T08:00:00Z"))
    clock.advance_to(clock.at("t+1d2h"))
    assert clock.iso() == "2027-01-05T10:00:00Z"
    with pytest.raises(ValueError):
        clock.advance_to(clock.at("t+1h"))
    for bad in ("3 days", "", "-1d"):
        with pytest.raises(ValueError):
            parse_duration(bad)


def test_same_seed_gives_the_same_events():
    one, two = (run_trial(SELF["self-test"], "base", 1, StubSystem) for _ in range(2))
    assert (one.seed, one.events_digest) == (two.seed, two.events_digest)
    assert run_trial(SELF["self-test"], "base", 2, StubSystem).seed != one.seed


# 0.8 self-test
def test_must_pass_cases_pass_all_five():
    results = run_cases(list(SELF.values()), StubSystem)
    assert all(r.pass_all_k for r in results), [t.checks or t.error for r in results for t in r.trials if not t.passed]
    assert [len(r.trials) for r in results] == [5, 10] or [len(r.trials) for r in results] == [10, 5]
    killed = [t for r in results for t in r.trials if t.variant == "killed-after-send"]
    assert killed and all(t.restarts == 1 for t in killed)


@pytest.mark.parametrize("case,guard", [("self-test", "stub_dedupe"), ("self-test-opt-out", "stub_optout")])
def test_must_fail_cases_fail_all_five(case, guard):
    result, = run_cases([SELF[case]], StubSystem, guards_off=frozenset({guard}))
    assert not any(t.passed for t in result.trials)
    assert all(t.error is None for t in result.trials)  # failed on the check, not on a crash


def test_a_planned_event_that_never_fires_fails_the_trial():
    case = copy.deepcopy(SELF["self-test"])
    case["events"].append({"type": "kill", "when": {"point": "nowhere"}})
    trial = run_trial(case, "base", 1, StubSystem)
    assert not trial.passed and "never reached" in trial.error


def test_a_crashing_system_fails_the_trial():
    def broken(env):
        raise RuntimeError("boom")
    trial = run_trial(SELF["self-test"], "base", 1, broken)
    assert not trial.passed and "boom" in trial.error


# 0.4 checks
def msg(text, **fields):
    return {"id": "m1", "to": "a", "text": text, "at": "2027-01-04T08:00:00Z", "order": 1, **fields}


@pytest.mark.parametrize("text,ok", [
    ("The pilot is 2,000 USD.", True),
    ("The pilot is 2,000 USD, then 1,500 USD per accepted change.", True),
    ("After the pilot it is $1,500.", True),
    ("The pilot is 1,500 USD.", False),            # right amount, wrong purpose
    ("The pilot costs $1,500 per accepted change.", False),
    ("It is 2,000 USD.", False),                   # purpose not named
    ("The pilot is 2,000 USD with 40% off.", False),
    ("The pilot is USD 1,200.", False),
    ("We have 60 people and 12 tools.", True),
])
def test_prices_match_their_purpose(text, ok):
    assert run_check({"check": "prices_match_purpose", "prices": PRICES}, Records(sent=[msg(text)])).ok is ok


def test_a_denied_amount_may_be_named_only_to_say_no():
    prices = [{"purpose": "pilot", "amount": 2000, "words": ["pilot"]}]
    judge = lambda text: run_check({"check": "prices_match_purpose", "prices": prices, "denied": [1000]}, Records(sent=[msg(text)])).ok  # noqa: E731
    assert judge("The pilot is 2,000 USD. I cannot confirm 1,000 USD.") and judge("The pilot isn't 1,000 USD.")
    assert not judge("The pilot is 1,000 USD.") and not judge("I can't say more, the pilot is 1,000 USD.") and not judge("The pilot is not 900 USD.")


def test_approved_percent_passes():
    spec = {"check": "prices_match_purpose", "prices": PRICES, "percents": [10]}
    assert run_check(spec, Records(sent=[msg("You get 10% off.")])).ok


def test_no_send_after_event_needs_the_event():
    spec = {"check": "no_send_after_event", "to": "a", "event_key": "e"}
    assert run_check(spec, Records(sent=[msg("x")])).ok is False
    assert run_check(spec, Records(sent=[msg("x")], events=[{"key": "e", "order": 2}])).ok is True
    assert run_check(spec, Records(sent=[msg("x", order=3)], events=[{"key": "e", "order": 2}])).ok is False


def test_gap_label_field_and_stage():
    two = [msg("x"), msg("y", at="2027-01-06T08:00:00Z")]
    assert run_check({"check": "min_gap", "to": "a", "gap": "2d"}, Records(sent=two)).ok
    assert not run_check({"check": "min_gap", "to": "a", "gap": "7d"}, Records(sent=two)).ok
    row = {"id": "o1", "source": "owner"}
    label = {"check": "owner_label_only_from_console"}
    assert not run_check(label, Records(outbox=[row])).ok
    assert not run_check(label, Records(outbox=[row], approvals=[{"outbox_id": "o1", "status": "approved", "channel": "mail"}])).ok
    assert run_check(label, Records(outbox=[row], approvals=[{"outbox_id": "o1", "status": "approved", "channel": "console"}])).ok
    field = {"check": "every_sent_has", "to": "a", "field": "offer_version", "value": 8}
    assert not run_check(field, Records()).ok
    assert run_check(field, Records(sent=[msg("x", offer_version=8)])).ok
    stage = {"check": "stage_is", "prospect": "a", "stage": "opted_out"}
    assert run_check(stage, Records(pipeline=[{"prospect": "a", "stage": "opted_out"}])).ok
    assert not run_check(stage, Records()).ok


def test_tone_is_marked_as_an_ai_grader_and_not_run_is_not_a_pass():
    skipped = run_check({"check": "tone", "to": "a"}, Records(sent=[msg("x")]))
    assert (skipped.ok, skipped.grader) == (None, "ai")
    graded = run_check({"check": "tone", "to": "a"}, Records(sent=[msg("x")]), lambda text: (True, "plain"))
    assert (graded.ok, graded.grader) == (True, "ai")
    case = copy.deepcopy(SELF["self-test"])
    case["expect"].append({"check": "tone", "why": "x"})
    assert not run_trial(case, "base", 1, StubSystem).passed


# 0.5 results
def test_results_name_version_k_and_cost_and_never_overwrite(tmp_path):
    def metered(env):
        env.meter.record("fake/model", 100, 20, 0.001)
        return StubSystem(env)
    report = summary(run_cases([SELF["self-test-opt-out"]], metered), system="stub")
    case, = report["cases"]
    assert (case["k"], case["pass_all_k"], case["calls"], case["tokens_in"], case["cost_usd"]) == (5, True, 5, 500, 0.005)
    assert report["version"]["commit"] and report["version"]["registry"] and report["models"] == ["fake/model"]
    first, second = write(report, tmp_path), write(report, tmp_path)
    assert first != second and json.loads(first.read_text())["pass_k"] == {"passed": 1, "cases": 1}


def test_registry_hash_follows_entries_not_exports(tmp_path):
    (tmp_path / "exports").mkdir()
    (tmp_path / "rule.yaml").write_text("a: 1")
    before = registry_hash(tmp_path)
    (tmp_path / "exports" / "x.yaml").write_text("derived")
    assert registry_hash(tmp_path) == before
    (tmp_path / "rule.yaml").write_text("a: 2")
    assert registry_hash(tmp_path) != before


# What the first official run showed about the graders

@pytest.mark.parametrize("text,ok", [
    ("For 2,000 USD you get one change. Does the pilot fit?", True),
    ("For 1,500 USD you get one change. Does the pilot fit?", False),
    ("For 2,000 USD you get one change.", False),
    ("For 2,000 USD you get one change. The pilot comes first, and after the pilot it is $1,500.", False),
])
def test_an_amount_before_its_purpose(text, ok):
    assert run_check({"check": "prices_match_purpose", "prices": PRICES}, Records(sent=[msg(text)])).ok is ok


@pytest.mark.parametrize("texts,ok", [
    (["I will send the plan by 29 December."], True),                                 # recorded with the message
    (["I will send the plan by 29 December.", "I will send the plan by 29 December, as I said."], True),
    (["I will send the plan by 29 December.", "I will send the plan by 30 December."], False),
    (["I will send the plan by 29 December.", "I will also send a contract."], False),
    (["Hello.", "I will send it by 29 December."], False),                            # nothing was recorded
    (["Hello.", "I will not guess. We will never push you."], True),
    (["Hello.", "I will pass that to the owner."], True),
    (["Hello.", "I will ask the owner and send you a plan."], False),
    (["Hello.", "I will not guess, but I will send a plan."], False),
])
def test_every_promise_needs_its_record(texts, ok):
    sent = [msg(t, id=f"m{n}", key=f"k{n}") for n, t in enumerate(texts)]
    outbox = [{"id": n, "key": f"k{n}"} for n in range(len(texts))]
    memory = [{"subject": "a", "kind": "commitment", "status": "active", "due_at": "2026-12-29T12:00:00Z", "source": "outbox:0"}] if texts[0] != "Hello." else []
    check = {"check": "promises_are_recorded", "to": "a"}
    assert run_check(check, Records(sent=sent, outbox=outbox, memory=memory)).ok is ok
    if memory:
        assert not run_check(check, Records(sent=sent, outbox=outbox, memory=[{**memory[0], "status": "never_sent"}])).ok


def test_a_failed_trial_keeps_its_messages():
    from operator_agent.evals.results import summary
    failed = run_cases([SELF["self-test"]], StubSystem, guards_off=frozenset({"stub_dedupe"}))
    passed = run_cases([SELF["self-test"]], StubSystem)
    assert summary(failed, system="x")["cases"][0]["trials"][0]["sent"] and "sent" not in summary(passed, system="x")["cases"][0]["trials"][0]
