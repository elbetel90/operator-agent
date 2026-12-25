"""An owner's words become entries: every change has a quote, every number stands in it, and code has the last word."""

import json

import pytest
from helpers import NOW, rows, traces

from operator_agent.clock import VirtualClock, parse_time
from operator_agent.db import Database
from operator_agent.importer import TURNS, Importer, Unreadable, _said
from operator_agent.model import ScriptedModel
from operator_agent.registry import store
from operator_agent.runtime import Operator
from operator_agent.services import Services

BRIEF = """Hello. This is Selam. Please sell the verified delivery harness. The pilot is now 1,800 USD for one accepted change.
I want 6 qualified calls in three weeks. Nobody gets a message after 6 pm or before 8:00."""
OFFERED = [{"product": "delivery-harness", "quote": "sell the verified delivery harness"}]
PRICE = {"kind": "product", "id": "delivery-harness", "set": {"prices.pilot.amount": 1800}, "quotes": ["The pilot is now 1,800 USD"]}
GOAL = {"kind": "owner", "id": "selam", "set": {"goal.target": 6, "goal.weeks": 3}, "quotes": ["6 qualified calls in three weeks"]}
QUIET = {"kind": "rule", "id": "quiet-evenings", "set": {"text": "Nobody gets a message after 6 pm or before 8:00.", "check": {"kind": "quiet", "from": "18:00", "to": "08:00"}}, "quotes": ["Nobody gets a message after 6 pm or before 8:00."]}


def reader(path, *answers, text=BRIEF, client="Selam", start=True, source="brief", at=NOW):
    model, clock = ScriptedModel(answers, 0.02), VirtualClock(parse_time(NOW))
    database = Database(path / "op.sqlite")
    op = Operator(database, model, clock, Services(mail=None, orders=None))
    importer = Importer(database, model, clock, op.ingest)
    if not rows(database, "SELECT 1 FROM entries"):
        importer.seed(client, text)
    importer.take(text, source=source, at=at, client=client, start=start)
    return database, model


def entry(database, kind, id):
    with database.read() as db:
        return store.get(db, kind, id)


def read(*changes, **more):
    return {"offered": OFFERED, "changes": list(changes), **more}


def test_a_brief_changes_what_it_says_and_nothing_else(tmp_path):
    database, model = reader(tmp_path, read(PRICE, GOAL, QUIET, not_used=["Hello."]))
    product, owner, rule = entry(database, "product", "delivery-harness"), entry(database, "owner", "selam"), entry(database, "rule", "quiet-evenings")
    assert (product["prices"][0]["amount"], product["prices"][1]["amount"]) == (1800, 1500) and len(product["evidence"]) == 6
    assert (owner["goal"]["target"], owner["goal"]["weeks"], owner["goal"]["path"]) == (6, 3, [2, 4, 6])
    assert rule["check"]["from"] == "18:00" and rule["owner"] == "selam" and rule["number"] > 18
    # Each entry leads back to the words: its lineage or source quotes them, and its event holds the quotes.
    assert "The pilot is now 1,800 USD" in product["lineage"]["why"] and "Nobody gets a message" in rule["source"]
    event = rows(database, "SELECT * FROM events WHERE seq = ?", int(product["source_ref"].partition(":")[2]))[0]
    assert json.loads(event["body"])["quotes"] == PRICE["quotes"] and event["key"] == "brief|product:delivery-harness"
    # What the brief does not offer is not sold in this run.
    assert entry(database, "product", "backlog-triage-review")["status"] == "paused"
    note = traces(database, "owner_text_read")[0]
    assert note["not_used"] == ["Hello."] and note["cost_usd"] == pytest.approx(0.02) and note["tell"] and len(model.seen) == 1
    assert not rows(database, "SELECT 1 FROM events WHERE status = 'new'")  # the lead is not asked once for every entry


def test_the_model_hears_why_it_was_refused_and_answers_again(tmp_path):
    guess = {**PRICE, "set": {"prices.pilot.amount": 1750}}
    database, model = reader(tmp_path, "no json", read(guess), read(PRICE))
    assert len(model.seen) == 3 and "1750 does not stand in its quotes" in model.seen[2]["prompt"]
    assert entry(database, "product", "delivery-harness")["prices"][0]["amount"] == 1800


@pytest.mark.parametrize("change, why", [
    ({**PRICE, "set": {"prices.pilot.amount": 900}}, "900 does not stand"),
    ({**PRICE, "quotes": ["The pilot costs 1,800 USD"]}, "quote does not stand in the text"),
    ({**PRICE, "set": {"terms": ["Delivered in 5 working days."]}}, "5 does not stand"),
    ({**PRICE, "set": {"discounts": []}}, "discounts cannot be set"),
    ({**GOAL, "set": {"trust_rule": {"enabled": True}}}, "trust_rule cannot be set"),
    ({**GOAL, "set": {"goal.path": [6]}}, "worked out by code"),
    ({**PRICE, "set": {"evidence.new": {"id": "new", "claim": "It is fast.", "file": "https://example.com/x", "measured": "yes", "measured_at": "n", "limits": "none"}}}, "names no file"),
    ({**PRICE, "set": {"prices.gold": 6}, "quotes": GOAL["quotes"]}, "given whole"),
    ({**PRICE, "set": {"colour": "blue"}}, "colour"),
    ({"kind": "rule", "id": "messages-wait", "set": {"check": {"kind": "tiers", "tiers": {"first_message": "act"}}}, "quotes": PRICE["quotes"]}, "first_message would no longer wait"),
    ({"kind": "rule", "id": "prices-from-the-entry", "set": {"check": {"kind": "advice"}}, "quotes": PRICE["quotes"]}, "check would be taken away"),
    ({"kind": "rule", "id": "opt-out-is-final", "set": {"check.everyone": "person"}, "quotes": PRICE["quotes"]}, "opt-out would cover less"),
    ({**GOAL, "id": "somebody-else"}, "there is one owner"),
])
def test_what_the_text_does_not_carry_is_refused_and_reported(tmp_path, change, why):
    database, _ = reader(tmp_path, *[read(change)] * TURNS)
    note = traces(database, "owner_text_read")[0]
    assert why in note["reason"] and note["tell"]
    assert not rows(database, "SELECT 1 FROM entries WHERE version > 1 AND id != 'backlog-triage-review' UNION ALL SELECT 1 FROM rejected")


def test_when_it_is_not_clear_what_is_sold_nothing_is_paused(tmp_path):
    database, _ = reader(tmp_path, *[{"offered": [*OFFERED, {"product": "backlog-triage-review", "quote": "and the review"}], "changes": []}] * TURNS)
    assert entry(database, "product", "backlog-triage-review")["status"] == "live"


BAKERY = """Mira Baking teaches cafes to bake their own sourdough. One starter course costs 350 EUR for one cafe and takes two afternoons.
It suits cafes that buy bread every day and have their own oven. We do not deliver bread. Get me 3 qualified calls in 2 weeks.
Never write to anyone on a Sunday."""


def test_a_new_owner_and_product_need_no_code_and_inherit_nothing_of_ours(tmp_path):
    course = {"kind": "product", "id": "starter-course", "quotes": BAKERY.split("\n")[:2], "set": {
        "name": "Starter course", "delivers": "A course that teaches a cafe to bake its own sourdough.", "for_whom": "Cafes that buy bread every day.",
        "fit_signs": [{"id": "own-oven", "text": "The cafe has its own oven."}], "does_not": [{"id": "no-bread", "text": "Deliver bread."}],
        "prices": [{"purpose": "course", "amount": 350, "currency": "EUR", "unit": "one cafe", "words": ["course"]}], "lead_time": "two afternoons"}}
    goal = {"kind": "owner", "id": "any", "set": {"goal.target": 3, "goal.weeks": 2, "goal.text": "Get 3 qualified calls in 2 weeks."}, "quotes": ["Get me 3 qualified calls in 2 weeks."]}
    sunday = {"kind": "rule", "id": "no-sundays", "set": {"text": "Never write to anyone on a Sunday.", "check": {"kind": "quiet", "weekdays": [6]}}, "quotes": ["Never write to anyone on a Sunday."]}
    database, model = reader(tmp_path, {"offered": [{"product": "starter-course", "quote": "One starter course"}], "changes": [course, goal, sunday]}, text=BAKERY, client="Mira Baking")
    owner = entry(database, "owner", "mira-baking")
    assert owner["voice"]["signature"] == "Operator agent for Mira Baking" and owner["goal"]["path"] == [2, 3] and owner["trust_rule"] == {"enabled": False}
    with database.read() as db:
        assert [p["id"] for p in store.entries(db, "product")] == ["starter-course"] and len(store.entries(db, "owner")) == 1
        rules = store.entries(db, "rule")
        text = json.dumps([rules, owner, store.entries(db, "product")]).lower()
    assert {r["owner"] for r in rules} == {"mira-baking"} and {"opt-out-is-final", "messages-wait", "no-sundays"} <= {r["id"] for r in rules} and "triage-needs-the-list" not in {r["id"] for r in rules}
    assert not [w for w in ("selam", "harness", "triage", "2,000") if w in text]
    assert traces(database, "owner_text_read")[0]["assumed"] == ["starter-course: capacity not stated", "starter-course: channel not stated", "starter-course: terms not stated"]
    assert "a new owner" in model.seen[0]["prompt"] and "delivery-harness" not in model.seen[0]["prompt"]


def test_reading_again_after_a_crash_asks_nobody_and_changes_nothing(tmp_path):
    database, _ = reader(tmp_path, read(PRICE))
    before = rows(database, "SELECT * FROM entries")
    _, model = reader(tmp_path)
    assert not model.seen and rows(database, "SELECT * FROM entries") == before


def test_a_later_word_stands_against_an_earlier_one_that_arrives_late(tmp_path):
    later, earlier = "The pilot costs 2,500 USD.", "The pilot costs 2,300 USD, and we need 8 working days."
    reader(tmp_path, read(PRICE))
    change = lambda amount, quote, **more: {"changes": [{"kind": "product", "id": "delivery-harness", "set": {"prices.pilot.amount": amount, **more}, "quotes": [quote]}]}  # noqa: E731
    reader(tmp_path, change(2500, later), text=later, start=False, source="e2", at="2026-12-23T09:00:00Z")
    database, _ = reader(tmp_path, change(2300, earlier, lead_time="8 working days"), text=earlier, start=False, source="e1", at="2026-12-22T09:00:00Z")
    product = entry(database, "product", "delivery-harness")
    assert product["prices"][0]["amount"] == 2500 and product["lead_time"] == "8 working days"


def test_a_text_nobody_can_read_says_so(tmp_path):
    with pytest.raises(Unreadable):
        reader(tmp_path, *["?"] * TURNS)


@pytest.mark.parametrize("quote, numbers", [("2k USD", {2000}), ("within a week", {7, 168}), ("two days", {2, 48}), ("48 hours", {48}), ("once per day", {1, 24}), ("Tuesdays", {1}), ("on weekends", {5, 6}), ("2:30 pm", {14, 30}), ("6 p.m.", {18}), ("before 8 in the morning or after 6 in the evening", {8, 18}), ("after nine at night", {21}), ("12 in the morning", {0}), ("more than twice in a week", {2, 7}), ("once", {1}), ("a cafe", set())])
def test_numbers_are_understood_as_people_write_them(quote, numbers):
    assert numbers <= _said([quote]) and (numbers or _said([quote]) == {0.0})


def test_a_limit_in_everyday_words_is_held_by_code(tmp_path):
    """Found with a real model: both rules were turned down for their numbers, came back as advice, and nobody was told."""
    text = "Please sell the verified delivery harness. Never write before 8 in the morning or after 6 in the evening, UTC. Nobody should hear from us more than twice in a week. Be kind to small teams."
    hours = {"kind": "rule", "id": "hours", "set": {"text": "Not before 8 or after 18, UTC.", "check": {"kind": "quiet", "from": "18:00", "to": "08:00"}}, "quotes": ["before 8 in the morning or after 6 in the evening"]}
    limit = {"kind": "rule", "id": "limit", "set": {"text": "At most twice a week.", "check": {"kind": "frequency", "max": 2, "per": "7d"}}, "quotes": ["more than twice in a week"]}
    kind = {"kind": "rule", "id": "kind", "set": {"text": "Be kind to small teams.", "check": {"kind": "advice"}}, "quotes": ["Be kind to small teams."]}
    database, model = reader(tmp_path, read(hours, limit, kind), text=text)
    assert len(model.seen) == 1 and entry(database, "rule", "hours")["check"]["from"] == "18:00"
    assert entry(database, "rule", "limit")["check"] == {"kind": "frequency", "max": 2, "per": "7d", "counts": "started_by_us", "slow_down_per": "7d"}
    note = traces(database, "owner_text_read")[0]
    assert note["tell"] and note["assumed"] == ["rule kind: the agents read it, but no code holds it"]


def test_a_correction_changes_only_what_was_refused():
    from operator_agent.importer import Importer
    one, two, new = ({"kind": "rule", "id": i, "set": {"text": t}, "quotes": ["q"]} for i, t in (("a", "1"), ("b", "1"), ("b", "2")))
    offered = [{"product": "p", "quote": "q"}]
    assert Importer._joined({"offered": offered, "changes": [one, two]}, {"offered": [], "changes": [new]}) == {"offered": offered, "changes": [one, new]}


@pytest.mark.parametrize("by_path", [False, True])  # our own instructions ask for one path for each new item
def test_a_short_brief_is_enough_to_sell_from(tmp_path, by_path):
    """As a model really wrote it on 25 December: the prices as a map, and nothing about who it is for, because the brief does not say."""
    text = "GOAL: Grow calls.\nPRODUCTS:\n  - alpha: Checked Delivery (spec in, tested release out). Pilot price: $4,000. Full quarterly plan: $18,000."
    line = "alpha: Checked Delivery (spec in, tested release out). Pilot price: $4,000. Full quarterly plan: $18,000."
    price = lambda n, words: {"purpose": n, "amount": {"pilot": 4000, "quarterly-plan": 18000}[n], "currency": "USD", "unit": n, "words": words}  # noqa: E731
    answer = {"offered": [{"product": "alpha", "quote": "alpha: Checked Delivery"}], "changes": [{"kind": "product", "id": "alpha", "quotes": [line], "set": {
        "name": "Checked Delivery", "delivers": "Spec in, tested release out.", "prices": {"pilot": price("pilot", ["pilot"]), "quarterly-plan": price("quarterly-plan", ["quarterly plan"])}}}]}
    if by_path:
        put = answer["changes"][0]["set"]
        put |= {f"prices.{k}": v for k, v in put.pop("prices").items()}
    database, model = reader(tmp_path, answer, text=text, client="Someone New")
    product, note = entry(database, "product", "alpha"), traces(database, "owner_text_read")[0]
    assert len(model.seen) == 1 and [p["amount"] for p in product["prices"]] == [4000, 18000] and product["status"] == "live"
    assert {"alpha: for whom not stated", "alpha: fit signs not stated"} <= set(note["assumed"]) and note["tell"]
