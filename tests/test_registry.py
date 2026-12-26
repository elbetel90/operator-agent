import copy
import json

import pytest
import yaml
from helpers import NOW, loaded

from operator_agent import context, parts
from operator_agent.registry import render, store
from operator_agent.registry.store import FOLDERS, SEEDS, entries, get, import_folder, live_products, put, rules_for


def seed(kind, name):
    return yaml.safe_load((SEEDS / FOLDERS[kind] / f"{name}.yaml").read_text())


@pytest.fixture
def db(tmp_path):
    with loaded(tmp_path).write() as conn:
        yield conn


def test_the_seeds_cover_what_the_requirements_ask(db):
    rules = entries(db, "rule")
    assert len(rules) >= 10 and [r["number"] for r in rules] == list(range(1, len(rules) + 1))
    kinds = {r["check"]["kind"] for r in rules} | {t for r in rules for t in r["check"].get("tiers", {})}
    assert kinds >= {"contact", "frequency", "opt_out", "quote_price", "offer_discount", "submit_order"}
    owner = entries(db, "owner")[0]
    assert owner["goal"]["target"] == 5 and len(owner["goal"]["counts_when"]) == 4
    assert {a["id"] for a in entries(db, "agent") if not a.get("abstract")} == {"lead", "research", "outreach", "conversation", "pilot", "publisher"}
    assert len({json.dumps(a["context_recipe"]) for a in entries(db, "agent")}) == 7


def test_every_harness_claim_and_gap_points_to_a_pinned_file(db):
    p = get(db, "product", "delivery-harness")
    for x in p["evidence"] + p["known_gaps"]:
        assert "/blob/3c50e856ee25e63c7cbfde8870c650960d2d1ead/" in x["file"]
    assert any("20 of 42" in g["text"] for g in p["known_gaps"])


@pytest.mark.parametrize("change, word", [
    (lambda p: p.pop("prices"), "prices"),
    (lambda p: p.update(colour="blue"), "colour"),
    (lambda p: p["objections"][0].update(evidence=["ev-none"]), "ev-none"),
    (lambda p: p.update(agents=["nobody"]), "nobody"),
    (lambda p: p.update(owner="nobody"), "nobody"),
    (lambda p: p["evidence"].append(p["evidence"][0]), "more than once"),
    (lambda p: p["discounts"].append(dict(prospect="x", purpose="none", percent=10, approved_by="o", approved_at=NOW)), "none"),
])
def test_a_failing_entry_is_kept_apart_and_the_old_one_stays(db, change, word):
    body = seed("product", "delivery-harness")
    change(body)
    result = put(db, "product", body, at=NOW, source="test")
    assert not result.ok and word in " ".join(result.errors)
    assert get(db, "product", "delivery-harness")["version"] == 1
    assert db.execute("SELECT COUNT(*) FROM rejected").fetchone()[0] == 1
    original = seed("product", "delivery-harness")
    assert original.items() <= get(db, "product", "delivery-harness").items()


@pytest.mark.parametrize("change, word", [
    (lambda a: a["tools"].append({"name": "delete_everything", "tier": "act"}), "delete_everything"),
    (lambda a: a["context_recipe"].append({"source": "pipeline_counts", "budget": 10}), "keeps out"),
    (lambda a: a["context_recipe"].append({"source": "secrets", "budget": 10}), "secrets"),
    (lambda a: a.update(triggers=["new_prospect"]), "already goes to"),
    (lambda a: a.update(skip_opt_out=True), "skip_opt_out"),  # no field can switch a guard off
    (lambda a: a.update(skills=["none"]), "none"),
    (lambda a: a.update(extends="lead"), "not a base record"),
])
def test_an_agent_that_breaks_a_rule_of_the_design_is_refused(db, change, word):
    body = seed("agent", "outreach")
    change(body)
    result = put(db, "agent", body, at=NOW, source="test")
    assert not result.ok and word in " ".join(result.errors)


def test_a_base_change_reaches_its_agents_and_cannot_break_them(db):
    base = seed("agent", "prospect-facing")
    base["budget"]["max_turns"] = 2
    assert put(db, "agent", base, at=NOW, source="test").version == 2
    assert get(db, "agent", "outreach")["budget"]["max_turns"] == 2
    assert get(db, "agent", "outreach")["ref"] == "agent:outreach@1+prospect-facing@2"
    broken = copy.deepcopy(base)
    broken["kept_out"].append("prices")  # conversation reads the offer
    result = put(db, "agent", broken, at=NOW, source="test")
    assert not result.ok and "breaks 'conversation'" in " ".join(result.errors)


def test_a_price_change_is_a_new_version_and_the_same_entry_is_not(db):
    body = seed("product", "delivery-harness")
    assert put(db, "product", body, at=NOW, source="again").version == 1
    body["prices"][0]["amount"] = 2200
    assert put(db, "product", body, at="2026-12-22T09:00:00Z", source="owner decision 4").version == 2
    now = get(db, "product", "delivery-harness")
    assert (now["prices"][0]["amount"], now["effective_at"], now["source_ref"]) == (2200, "2026-12-22T09:00:00Z", "owner decision 4")
    assert "2,200 USD" in render.offer_md(db) and "2,000 USD" not in render.offer_md(db)
    assert db.execute("SELECT COUNT(*) FROM entries WHERE id = 'delivery-harness'").fetchone()[0] == 2


@pytest.mark.parametrize("status", ["draft", "paused", "retired"])
def test_only_live_products_are_offered(db, status):
    body = {**seed("product", "delivery-harness"), "status": status}
    assert put(db, "product", body, at=NOW, source="test").ok
    assert [p["id"] for p in live_products(db, "conversation")] == ["backlog-triage-review"]
    assert "2,000 USD" not in render.offer_md(db)


def test_rules_reach_only_their_scope(db):
    def ids(agent, products):
        return {r["id"] for r in rules_for(db, agent, products)}
    assert "one-question-at-a-time" in ids("conversation", []) and "one-question-at-a-time" not in ids("outreach", [])
    assert "triage-needs-the-list" in ids("outreach", ["backlog-triage-review"]) and "triage-needs-the-list" not in ids("outreach", ["delivery-harness"])


def test_the_documents_in_the_repository_match_the_seeds(db):
    assert (store.ROOT / "OFFER.md").read_text() == render.offer_md(db)
    assert (store.ROOT / "RULES.md").read_text() == render.rules_md(db)


def test_every_version_is_exported(db, tmp_path):
    body = seed("rule", "03-contact-frequency")
    body["check"]["max"] = 2
    put(db, "rule", body, at=NOW, source="owner")
    count = store.export(db, tmp_path / "x")
    assert count == db.execute("SELECT COUNT(*) FROM entries").fetchone()[0] == len(list((tmp_path / "x").rglob("*.json")))
    assert json.loads((tmp_path / "x/rules/contact-frequency@2.json").read_text())["entry"]["check"]["max"] == 2


def test_an_unreadable_file_is_refused_with_one_reason(db, tmp_path):
    (tmp_path / "products").mkdir()
    (tmp_path / "products" / "bad.yaml").write_text("id: {a: b: c")
    [result] = import_folder(db, tmp_path, at=NOW)
    assert len(result.errors) == 1 and "YAML" in result.errors[0]


def test_every_source_and_label_has_code_behind_it():
    assert set(context.READERS) == set(parts.SOURCES)
    assert set(context.OUTSIDE) <= set(parts.SOURCES)
