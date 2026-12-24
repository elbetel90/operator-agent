"""Every company is judged against the fit signs before outreach, and one that does not fit is never contacted."""

import json
import re

import pytest
from helpers import NOW, World, rows, traces, write

from operator_agent import research
from operator_agent.market.files import into_directory, load_market
from operator_agent.model import Answer
from operator_agent.registry import store

M = load_market()
SIGNS = {"delivery-harness": ["small-backlog", "known-stack", "hosts-itself", "budget"], "backlog-triage-review": ["long-backlog", "can-share", "budget"]}
HELLO = "Hello. Which change on your list has waited longest?"


def judged(fit=True, product="delivery-harness", met=("small-backlog",), unknown=None, **more):
    unknown = [s for s in SIGNS.get(product, []) if s not in met] if unknown is None else unknown
    args = {"fit": fit, "product": product, "signs_met": list(met), "signs_unknown": list(unknown), "reason": "their list says so", **more}
    return {"reason": "r", "actions": [{"tool": "qualify", "args": args}]}


def market(tmp_path, answers, *companies):
    """A world that knows only these companies of the simulated market."""
    w = World(tmp_path, answers)
    with w.database.write() as db:
        db.execute("DELETE FROM directory"), db.execute("DELETE FROM pipeline")
        into_directory(db, M)
        if companies:
            db.execute(f"DELETE FROM directory WHERE company NOT IN ({','.join('?' * len(companies))})", companies)
    return w


def beat(w, key="h"):
    w.op.ingest({"type": "heartbeat", "key": key})
    w.op.work()


def stage(w):
    return {r["person"]: r["stage"] for r in rows(w.database, "SELECT person, stage FROM pipeline")}


def current(w, company):
    with w.database.read() as db:
        return research.decision(db, company)


def test_a_fit_goes_to_outreach_and_the_first_message_waits_for_the_owner(tmp_path):
    w = market(tmp_path, [judged(decides="pellin/rahel"), write("draft_message", HELLO)], "pellin")
    beat(w)
    assert stage(w) == {"pellin/rahel": "qualified"} and [a["kind"] for a in w.waiting()] == ["first_message"]
    seen = w.model.seen[1]["prompt"]
    assert "Nine small links to carrier systems" in seen and "Rahel, Head of operations, at Pellin Freight" in seen
    assert "Not known yet, so ask when it fits" in seen and "budget covers the pilot price" in seen
    w.decide()
    assert w.texts() == [HELLO] and stage(w) == {"pellin/rahel": "contacted"}


def test_a_company_that_does_not_fit_is_closed_with_its_reason(tmp_path):
    w = market(tmp_path, [judged(False, met=(), unknown=()), write("draft_message", HELLO)], "larkrise")
    beat(w)
    assert stage(w) == {"larkrise/mina": "unfit"} and current(w, "larkrise")["reason"] == "their list says so"
    w.op.ingest({"type": "qualified", "prospect": "larkrise/mina", "key": "forced"})  # even when somebody asks for a message
    w.op.work()
    assert not w.mail.sent and not w.outbox()
    beat(w, "h2")
    assert len(w.model.seen) == 2  # it is not judged again


@pytest.mark.parametrize("bad, says", [
    (judged(product="magic"), "no live product 'magic'"),
    (judged(met=("small-backlog", "shiny")), "no fit signs \\['shiny'\\]"),
    (judged(unknown=["known-stack"]), "\\['budget', 'hosts-itself'\\] are not met"),
    (judged(met=()), "no sign is met"),
    (judged(unknown=["small-backlog", "known-stack", "hosts-itself", "budget"]), "both met and unknown"),
    (judged(decides="Abel"), "decides must be the id of one person"),
])
def test_a_decision_against_our_records_goes_back_to_the_agent(tmp_path, bad, says):
    w = market(tmp_path, [bad, judged(decides="corvane/abel"), write("draft_message", HELLO)], "corvane")
    beat(w)
    assert re.search(says, w.model.seen[1]["prompt"]) and stage(w) == {"corvane/abel": "qualified"}


def test_a_company_nobody_decided_on_is_tried_three_times_and_reported_once(tmp_path):
    w = market(tmp_path, [judged(met=())] * 6, "pellin")
    for n in range(6):
        beat(w, f"h{n}")
    assert len(rows(w.database, "SELECT * FROM events WHERE type = 'new_prospect'")) == 3
    assert [t["company"] for t in traces(w.database, "not_qualified")] == ["pellin"] and not stage(w)


def test_somebody_who_wrote_first_is_not_sent_a_first_message(tmp_path):
    w = market(tmp_path, [judged(decides="pellin/rahel")], "pellin")
    with w.database.write() as db:
        db.execute("INSERT INTO pipeline (person, company, stage, updated_at) VALUES ('pellin/rahel', 'pellin', 'in_conversation', ?)", (NOW,))
    w.op.ingest({"type": "new_prospect", "company": "pellin", "key": "n"})
    w.op.work()
    assert stage(w) == {"pellin/rahel": "in_conversation"} and len(w.model.seen) == 1


def test_a_search_starts_only_companies_that_are_new(tmp_path):
    w = market(tmp_path, [], "pellin", "oakmere", "larkrise")
    with w.database.write() as db:
        assert research.search(db, "libraries freight", NOW) is None
        assert research.search(db, "libraries freight", NOW) == "no company there that is new to us"
    assert [r["company"] for r in rows(w.database, "SELECT company FROM events ORDER BY seq")] == ["oakmere", "pellin"]


def test_a_repeated_heartbeat_starts_no_second_research(tmp_path):
    w = market(tmp_path, [], "pellin")
    for n in range(3):
        w.op.ingest({"type": "heartbeat", "key": f"h{n}"})
    assert len(rows(w.database, "SELECT * FROM events WHERE type = 'new_prospect'")) == 1


def test_forgetting_a_person_reaches_what_research_noted_about_the_company(tmp_path):
    w = market(tmp_path, [{**judged(decides="pellin/rahel", reason="Rahel decides alone"), "reason": "Rahel runs it"}, write("draft_message", HELLO)], "pellin")
    beat(w)
    w.op.ingest({"type": "forget", "prospect": "pellin/rahel", "channel": "console", "key": "f"})
    tables = json.dumps({t: rows(w.database, f"SELECT * FROM {t}") for t in ("memory", "traces", "events", "actions", "directory", "outbox", "approvals")})
    assert "Rahel" not in tables and "Nine small links" in tables
    beat(w, "h2")
    assert stage(w) == {"pellin/rahel": "opted_out"} and len(w.model.seen) == 2


class Researcher:
    """Judges every company as the market allows, and writes to the ones that fit."""

    def __init__(self):
        self.allowed = {c["id"]: c for c in M.companies}

    def complete(self, *, tier, system, prompt):
        if "- qualify:" not in system:
            return Answer(json.dumps(write("draft_message", HELLO)), "scripted", 1, 1, 0.0)
        c = next(c for c in M.companies if f'"{c["name"]}"' in prompt)
        fits = c["allows"]["fits"]
        who = next(p["id"] for p in c["people"] if p["say"] == "decides")
        done = judged(product=fits[0], met=SIGNS[fits[0]][:1], decides=who) if fits else judged(False, met=(), unknown=())
        return Answer(json.dumps(done), "scripted", 1, 1, 0.0)


def test_over_the_whole_market_only_companies_that_fit_get_a_message(tmp_path):
    w = market(tmp_path, [])
    w.op.executor.model = Researcher()
    beat(w)
    for a in w.waiting():
        w.op.ingest({"type": "owner_decision", "approval": a["id"], "decision": "approve", "channel": "console", "key": f"d{a['id']}"})
    w.op.work()
    fits = {c["id"] for c in M.companies if c["allows"]["fits"]}
    assert {m["to"].split("/")[0] for m in w.mail.sent} == fits and len(w.mail.sent) == len(fits)
    assert {p.split("/")[0] for p, s in stage(w).items() if s == "unfit"} == {c["id"] for c in M.companies} - fits
    allowed = {c["id"]: c["allows"]["fits"] for c in M.companies}
    with w.database.read() as db:
        assert research.wrong_fits(db, allowed) == {}
        assert set(research.wrong_fits(db, {**allowed, "pellin": [], "larkrise": ["delivery-harness"]})) == {"pellin", "larkrise"}


def test_the_signs_in_these_tests_are_the_real_ones(tmp_path):
    with World(tmp_path, []).database.read() as db:
        assert {p["id"]: [f["id"] for f in p["fit_signs"]] for p in store.entries(db, "product")} == SIGNS
