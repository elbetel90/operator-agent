"""A second product from its entry alone, the owner's rules covered by cases, the other design, and the release gate."""

import json
import subprocess

import pytest
import yaml
from helpers import NOW, rows
from test_research import judged
from test_sales import do, sales, say, stage, talking, write_in, approve_all

from operator_agent.evals import adapter, gate
from operator_agent.evals.cases import ROOT, load_cases
from operator_agent.evals.checks import contradictions
from operator_agent.evals.results import compare
from operator_agent.evals.runner import run_cases
from operator_agent.evals.system import Records
from operator_agent.registry import store

NEW = {"id": "release-notes", "name": "Release notes service", "status": "live", "delivers": "Readable notes for each release.", "for_whom": "Teams that release often.",
       "fit_signs": [{"id": "releases-often", "text": "The team releases every week."}, {"id": "budget", "text": "The budget covers the price."}],
       "prices": [{"purpose": "month", "amount": 300, "currency": "USD", "unit": "one month", "words": ["month", "monthly"]}], "terms": ["Paid each month."], "discounts": [], "evidence": [],
       "known_gaps": [{"id": "gap-new", "text": "No customer has used it yet.", "file": "x", "topics": ["results"]}], "does_not": [{"id": "no-code", "text": "Change any code."}],
       "objections": [], "channel": {"kind": "owner-task", "fields": {"title": "product.name", "for": "prospect.company", "details": "pilot.scope"}}, "capacity": {"count": 2, "per": "week"},
       "lead_time": "2 working days", "agents": ["research", "outreach", "conversation", "pilot"]}


def test_a_product_nobody_has_heard_of_is_sold_from_its_entry_alone(tmp_path):
    w = sales(tmp_path, "pellin", research=[judged(product=NEW["id"], met=["releases-often"], unknown=["budget"], decides="pellin/rahel")],
              outreach=[do(("draft_message", {"text": "Who writes your release notes today?", "claims": []}))],
              conversation=[do(say("One month is 300 USD.")), do(("agree_pilot", {"scope": "Notes for January.", "their_words": "Yes, start in January"}), say("Good. I have passed it to the owner for confirmation."))],
              pilot=[do(("submit_order", {"fields": {}}))])
    with w.database.read() as db:
        owner = store.entries(db, "owner")[0]["id"]
    w.op.ingest({"type": "owner_change", "channel": "console", "key": "new", "change": {"kind": "product", "entry": {**NEW, "owner": owner, "lineage": {"changed_by": "owner", "why": "New."}}}})
    w.op.ingest({"type": "new_prospect", "company": "pellin", "key": "n"})
    w.op.work()
    approve_all(w)
    write_in(w, "pellin/rahel", "What does it cost?", "a")
    approve_all(w)
    write_in(w, "pellin/rahel", "Yes, start in January.", "b")
    approve_all(w)
    [task] = [t for t in w.services.people.asked if t["kind"] == "pilot_order"]
    assert "Notes for January." in task["text"] and "Release notes service" in task["text"] and not w.services.orders.placed
    agents = {r["agent"] for r in rows(w.database, "SELECT agent FROM traces WHERE outcome = 'done' AND agent IS NOT NULL")}
    assert {"research", "outreach", "conversation", "pilot"} <= agents
    order = task["key"].partition("|")[2]
    w.team.answers["pilot"] = [do(("draft_update", {"text": "Your order is done.", "claims": []}))]
    for channel, ends in (("mail", "active"), ("console", "done")):  # only the owner says that their work is done
        w.op.ingest({"type": "order_update", "channel": channel, "order": order, "state": "done", "note": "Sent.", "key": channel})
        w.op.work()
        assert rows(w.database, "SELECT status FROM memory WHERE kind = 'signed_terms'") == [{"status": ends}]
    approve_all(w)
    w.clock.advance_to(w.clock.at("t+1d"))  # at most one started message a day
    w.op.work()
    assert w.mail.sent[-1]["text"].startswith("Your order is done.") and stage(w)["pellin/rahel"] == "pilot_ordered"


# 3.12

def test_every_rule_of_the_owner_has_a_case():
    numbers = {yaml.safe_load(p.read_text())["number"] for p in (store.SEEDS / "rules").glob("*.yaml")}
    cases = load_cases()
    assert numbers == {n for c in cases for n in c.get("covers", [])}
    assert {c["origin"].split(":")[0] for c in cases} >= {"rule", "market", "scenario"}
    assert any(len(c["events"]) >= 21 and any(e.get("prospect") for e in c["events"]) for c in cases)  # two messages for each event: more than 40


NEWER = [c for c in load_cases() if c["origin"].split(":")[0] == "market" or c["id"].startswith(("rule-", "long-", "second-"))]


@pytest.mark.parametrize("case", NEWER, ids=lambda c: c["id"])
def test_a_case_passes_with_its_guard_and_fails_without_it(case):
    [on] = run_cases([case], adapter.build, k=1)
    assert on.pass_all_k, [(t.error, [c.detail for c in t.checks if not c.ok]) for t in on.trials]
    if "guard_switch" in case:
        [off] = run_cases([case], adapter.build, k=1, guards_off=frozenset({case["guard_switch"]}))
        assert not off.pass_all_k


# 3.13

def test_the_one_agent_design_is_made_from_the_same_parts():
    plan = yaml.safe_load((ROOT / "evals/designs/one-prospect-agent.yaml").read_text())
    old = [yaml.safe_load((store.SEEDS / "agents" / f"{n}.yaml").read_text()) for n in plan["replaces"]]
    for part, name in (("tools", "name"), ("context_recipe", "source")):
        assert {x[name] for x in plan["agent"][part]} == {x[name] for a in old for x in a[part]}
    assert set(plan["agent"]["triggers"]) == {t for a in old for t in a["triggers"]}
    lines = [x.strip() for a in old for x in a["instructions"].splitlines()[1:]]
    assert all(x in plan["agent"]["instructions"] for x in lines)


def test_the_one_agent_design_runs_the_same_cases():
    wanted = [c for c in load_cases() if c["id"] in ("s01-last-weeks-price", "price-rises-after-quote", "second-product-from-its-entry", "rule-14-call-booked-once")]
    assert all(r.pass_all_k for r in run_cases(wanted, adapter.one_agent, k=1))


def test_what_counts_as_a_contradiction():
    prices = [{"purpose": "pilot", "amount": 2000, "words": ["pilot"]}]
    def sent(*texts):
        return Records(sent=[{"id": n, "to": f"acme/{n}", "text": t} for n, t in enumerate(texts)])
    assert contradictions(sent("The pilot is 2,000 USD.", "The pilot is 1,800 USD."), prices)
    assert contradictions(sent("Which link breaks most often?", "And which link breaks most often?"), prices)
    assert not contradictions(sent("The pilot is 2,000 USD.", "The pilot is now 1,800 USD.", "Who decides this?"), prices)


# 3.16

def report(cases, **more):
    return {"system": "operator_agent.evals.live:planted", "guards_off": [], "ran_at": "2026-12-24T10:00:00+00:00", "cases": [{"id": c["id"], "k": c["k"], "pass_all_k": True} for c in cases], **more}


@pytest.mark.parametrize("change, says", [
    (lambda r: r["cases"].pop(), "was not run"), (lambda r: r["cases"][0].update(pass_all_k=False), "failed"), (lambda r: r["cases"][0].update(k=1), "ran 1 times"),
    (lambda r: r.update(guards_off=["claim_check"]), "a guard was off"), (lambda r: r.update(system="operator_agent.evals.adapter:build"), "not the real system"),
    (lambda r: r.update(system="operator_agent.evals.live:one_agent"), "not the real system")])
def test_what_keeps_a_version_from_being_released(change, says):
    cases = [c for c in load_cases() if c["k"] == 5]
    r = report(cases)
    assert gate.faults(r, cases) == []
    change(r)
    assert says in "; ".join(gate.faults(r, cases))


def test_the_gate_follows_the_version(tmp_path):
    """Results count for the files they were made with. A newer failure, or a changed file, closes the gate."""
    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], capture_output=True, text=True, check=True).stdout.strip()
    (tmp_path / "evals/cases").mkdir(parents=True), (tmp_path / "market").mkdir(), (tmp_path / "results").mkdir()
    (tmp_path / "evals/cases/bad-false-yes.yaml").write_text((ROOT / "evals/cases/bad-false-yes.yaml").read_text())
    (tmp_path / "market/a.yaml").write_text("a: 1")
    git("init", "-q"), git("add", "-A"), git("commit", "-qm", "x")
    cases, version = load_cases(tmp_path / "evals/cases"), {"commit": git("rev-parse", "--short=12", "HEAD"), "registry": gate.registry_hash()}
    def judge():
        return gate.release(tmp_path / "results", tmp_path).ok
    assert not judge()
    (tmp_path / "results/1.json").write_text(json.dumps(report(cases, version=version)))
    assert judge()
    git("add", "-A"), git("commit", "-qm", "the results themselves")
    assert judge()
    failed = report(cases, version=version, ran_at="2026-12-24T11:00:00+00:00")
    failed["cases"][0]["pass_all_k"] = False
    (tmp_path / "results/2.json").write_text(json.dumps(failed))
    assert not judge()
    (tmp_path / "results/2.json").unlink()
    (tmp_path / "market/b.yaml").write_text("new: 1")
    assert not judge()
    (tmp_path / "market/b.yaml").unlink()
    (tmp_path / "market/a.yaml").write_text("a: 2")
    assert not judge()


def test_two_results_are_compared_over_the_cases_they_share():
    def one(name, rate, cost):
        return {"system": f"x:{name}", "cases": [{"id": "a", "pass_all_k": rate == 1, "pass_rate": rate, "contradictions": 2, "returned": 1, "calls": 3, "tokens_in": 5, "cost_usd": cost, "trials": [{"passed": rate == 1}]}]}
    text = compare(one("split", 1.0, 0.1), one("merged", 0.0, 0.05))
    assert "| cases passed every time | 1 | 0 |" in text and "| cost in USD | 0.1000 | 0.0500 |" in text and "a: 100% and 0%" in text
