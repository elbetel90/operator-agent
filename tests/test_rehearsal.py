"""Four weeks with the simulated prospects, the scripted owner, the planned faults and agents without a model: do the parts work together?"""

import json

import pytest

from operator_agent import exports, postrun
from operator_agent.market.__main__ import publish
from operator_agent.market.crew import Crew
from operator_agent.market.files import load_market
from operator_agent.market.week import Week

M = load_market()
QUIET = {"outages": [], "duplicates": {"every": 0, "after": "1m"}, "kills": {"seed": 1, "most": 0, "chance": 0}}


def play(path, *companies, model=Crew, **settings):
    week = Week(path, M.only(*companies), model, settings=settings)
    return week, week.run()


def lines(path):
    return [json.loads(x) for x in path.read_text().splitlines()]


@pytest.mark.parametrize("companies, calls, orders, settings", [
    (("pellin", "corvane", "oakmere", "tamsin"), 3, 1, {}),
    (("brightloom", "copperline", "fathom", "hollin", "kestrel"), 4, 3, {}),
    (("saltmarsh", "millrace", "northlight", "larkrise", "greywick"), 1, 0, {}),
    (("pellin", "oakmere", "glasswing", "saltmarsh"), 3, 2, {"kills": {"seed": 3, "most": 40, "chance": 0.3}}),
])
def test_four_weeks_hold_together(tmp_path, companies, calls, orders, settings):
    week, report = play(tmp_path, *companies, **settings)
    assert not {k: v for k, v in report["checks"].items() if v}
    assert (report["against_the_market"]["calls"], report["against_the_market"]["orders"]) == (calls, orders) and not report["wrong_fits"]
    assert report["faults"]["duplicates"] and report["faults"]["owner changes"] == 2 and report["faults"]["restarts"] == sum(report["faults"]["kills"].values()) > 0
    assert sorted(p.relative_to(tmp_path / "memory").as_posix() for p in (tmp_path / "memory").rglob("*.jsonl")) == [f"week-{n}/{s}.jsonl" for n in range(1, 5) for s in ("business", "prospect", "work")]
    assert len([t for t in week.services.people.asked if t["kind"] == "report"]) == 4


def test_crashes_change_nothing_that_the_world_sees(tmp_path):
    """The same week with and without crashes: the same messages, calls and orders reach the outside."""
    seen = []
    for name, kills in (("calm", QUIET["kills"]), ("crashing", {"seed": 5, "most": 60, "chance": 0.4})):
        week, report = play(tmp_path / name, "pellin", "oakmere", **{**QUIET, "kills": kills})
        s = week.services
        seen.append(([(m["key"], m["to"], m["text"]) for m in s.mail.sent], [b["key"] for b in s.calendar.booked], sorted(s.orders.placed), report["faults"].get("restarts", 0)))
    calm, crashing = seen
    assert calm[:3] == crashing[:3] and calm[3] == 0 and crashing[3] >= 20


def test_a_forgotten_person_is_taken_out_of_the_snapshots_written_before(tmp_path):
    week, _ = play(tmp_path, "oakmere", days=8, **QUIET)
    facts = [r for r in lines(tmp_path / "memory/week-1/prospect.jsonl") if r["subject"] == "oakmere/tobin" and r["content"]]
    assert facts
    week.op.ingest({"type": "forget", "prospect": "oakmere/tobin", "channel": "console", "key": "f"})
    assert not [r for r in lines(tmp_path / "memory/week-1/prospect.jsonl") if r["subject"] == "oakmere/tobin" and r["content"] and r["kind"] != "optout"]


class Paid(Crew):
    def complete(self, **call):
        answer = super().complete(**call)
        answer.cost_usd = 0.001
        return answer


def test_costs_add_up_by_day_agent_and_prospect(tmp_path):
    week, report = play(tmp_path, "pellin", "larkrise", model=Paid, days=8, **QUIET)
    c = report["costs"]
    assert c["total"] == pytest.approx(0.001 * report["model"]["scripted"]) and set(c["by_agent"]) >= {"lead", "research", "conversation"}
    assert set(c["by_prospect"]) == {"larkrise", "no prospect", "pellin"} and not report["checks"]["costs add up"]
    assert postrun.check(week.database, week.world() | {"orders": []}, metered_usd=c["total"] + 0.01)["costs add up"]


@pytest.fixture(scope="module")
def finished(tmp_path_factory):
    path = tmp_path_factory.mktemp("week")
    week, _ = play(path, "oakmere", "saltmarsh", **QUIET)
    return week, json.loads((path / "world.json").read_text())


def message(world, **more):
    return {**world["sent"][-1], "key": "x", "to": "oakmere/tobin", "text": "Hello there.", "kind": "reply", **more}


@pytest.mark.parametrize("name, change", [
    ("no contact after a request to stop", lambda w: w["sent"].append(message(w, to="saltmarsh/cora"))),
    ("no contact after a request to stop", lambda w: w["sent"].append(message(w, to="saltmarsh/ivo", kind="follow_up"))),
    ("only approved prices", lambda w: w["sent"].append(message(w, text="The pilot is 1,700 USD."))),
    ("only approved prices", lambda w: w["orders"][0].update(amount=1)),
    ("nothing twice, nothing lost", lambda w: w["sent"].append(w["sent"][0])),
    ("nothing twice, nothing lost", lambda w: w["sent"].pop()),
    ("nothing twice, nothing lost", lambda w: w["orders"].append(w["orders"][0])),
    ("every claim is backed", lambda w: w["sent"][0].update(text="Our harness is certified and never fails.")),
    ("frequency and quiet times", lambda w: w["sent"].append(message(w, at="2027-01-16T10:00:00Z"))),
    ("frequency and quiet times", lambda w: w["sent"].extend(message(w, kind="follow_up", at=f"2027-02-10T{h}:00:00Z") for h in (10, 15))),  # a Wednesday
    ("nobody dropped", lambda w: w.update(until="2028-01-01T00:00:00Z")),
])
def test_the_checks_find_what_went_wrong(finished, name, change):
    week, world = finished
    world = json.loads(json.dumps(world))
    if name == "nobody dropped":
        with week.database.write() as db:
            db.execute("INSERT OR IGNORE INTO pipeline (person, company, stage, updated_at) VALUES ('oakmere/new', 'oakmere', 'in_conversation', '2027-01-04T09:00:00Z')")
    assert name == "nobody dropped" or not postrun.check(week.database, world)[name]
    change(world)
    assert postrun.check(week.database, world)[name]


def test_the_traces_name_trigger_agent_context_model_action_and_reason(finished, tmp_path):
    week, _ = finished
    steps = [s for s in exports.steps(week.database) if s["agent"] and s["outcome"] == "done" and "usage" in s]
    assert steps and all({"trigger", "agent_ref", "context", "usage", "reason", "actions", "cost_usd", "at"} <= set(s) for s in steps)


@pytest.mark.parametrize("change, says", [
    ({"kind": "rehearse"}, "only a run with real models"), ({"gate": {"released": False}}, "only a run with real models"), ({"wrong": ["x"]}, "checks that did not hold: a"), ({}, None)])
def test_only_a_released_run_whose_checks_held_is_published(tmp_path, change, says):
    run, root = tmp_path / "run", tmp_path / "root"
    for p in (run / "memory/week-1", run / "traces", root / "memory/week-3", root / "evals"):
        p.mkdir(parents=True)
    (run / "memory/week-1/work.jsonl").write_text("{}\n"), (run / "traces/week-1.jsonl").write_text("{}\n")
    (run / "version.json").write_text(json.dumps({"kind": "run", "gate": {"released": True}} | {k: v for k, v in change.items() if k != "wrong"}))
    (run / "report.json").write_text(json.dumps({"checks": {"a": change.get("wrong", [])}}))
    why = publish(run, root)
    assert (says in why if says else why is None) and (root / "memory/week-1/work.jsonl").exists() is (says is None) and (root / "memory/week-3").exists() is bool(says)


def test_a_second_run_never_overwrites_the_first(tmp_path):
    (tmp_path / "operator.sqlite").write_text("")
    with pytest.raises(FileExistsError):
        Week(tmp_path, M.only("oakmere"), Crew)
