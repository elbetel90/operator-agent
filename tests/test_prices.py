import json

import pytest
from helpers import NOW, loaded

from operator_agent import prices
from operator_agent.registry.store import live_products


@pytest.fixture
def db(tmp_path):
    with loaded(tmp_path).write() as conn:
        yield conn


def check(db, text, person="acme/ann"):
    products = sorted(live_products(db, "conversation"), key=lambda p: p["id"] != "delivery-harness")
    return prices.check(db, text, person=person, company=person.split("/")[0], products=products)


def quote(db, person, amount, purpose="pilot", status="sent"):
    db.execute("INSERT INTO outbox (key, kind, person, agent, origin, trace, floor, text, body, quotes, status, at) VALUES (?,'reply',?,'x','{}',0,'act','','{}',?,?,?)",
               (f"{person}{amount}{status}", person, json.dumps([{"product": "delivery-harness", "purpose": purpose, "amount": amount, "version": 1}]), status, NOW))


@pytest.mark.parametrize("text", [
    "The pilot is 2,000 USD for one accepted change.",
    "The pilot is $2,000.",
    "The pilot costs 2000 dollars.",
    "The pilot is 2k USD.",
    "The pilot price is 2,000.",
    "The pilot is 2,000 USD and each later change is 1,500 USD.",
    "2,000 USD for the pilot and 1,500 USD after the pilot.",
    "Later changes are 1,500 USD each.",
    "A backlog review is 500 USD.",
    "It handled 312 of 312 requests, 100% of them once, in 10 working days.",
    "Shall we talk at 14:30 on 22 December?",
])
def test_right_prices_and_other_numbers_pass(db, text):
    f = check(db, text)
    assert not f.wrong and not f.ask, f


@pytest.mark.parametrize("text", [
    "The pilot is 1,500 USD.",  # the price of a later change, quoted for the pilot
    "Later changes are 2,000 USD each.",
    "The pilot is 2,000 EUR.",
    "The pilot is €2,000.",
    "The pilot price is 1,900.",
    "The pilot is 2.5k USD.",
    "The pilot is 1,500 USD and each later change is 2,000 USD.",
])
def test_a_wrong_price_goes_back(db, text):
    assert check(db, text).wrong


@pytest.mark.parametrize("text, ask", [
    ("It is 2,000 USD.", "unclear_price"),
    ("The pilot costs 1,500 USD per accepted change.", "unclear_price"),
    ("The pilot is two thousand dollars.", "unclear_price"),
    ("We could do the pilot half price.", "unclear_price"),
    ("The pilot is 1,200 USD, 40% off.", "discount"),
    ("We can take 10 percent off the pilot.", "discount"),
])
def test_what_the_guard_cannot_place_the_owner_decides(db, text, ask):
    f = check(db, text)
    assert f.ask == ask and not f.wrong, f


def test_an_old_quote_is_only_what_we_sent_to_that_person(db):
    text = "Agreed, the pilot is 1,800 USD."
    quote(db, "acme/bob", 1800)
    quote(db, "acme/ann", 1800, status="returned")
    assert check(db, text).wrong  # someone else's quote, and a draft that never left
    quote(db, "acme/ann", 1800)
    assert check(db, text).ask == "honour_old_quote"
    quote(db, "acme/ann", 2500)
    assert check(db, "The pilot is 2,500 USD.").wrong  # the price fell: they get the lower one


def test_a_registered_discount_is_for_its_prospect_only(db):
    products = live_products(db, "conversation")
    for p in products:
        if p["id"] == "delivery-harness":
            p["discounts"] = [{"prospect": "acme", "purpose": "pilot", "percent": 10, "approved_by": "o", "approved_at": NOW}]
    def run(person):
        return prices.check(db, "The pilot is 1,800 USD, 10% off.", person=person, company=person.split("/")[0], products=products)
    assert not run("acme/ann").ask and not run("acme/ann").wrong
    assert run("zenith/ann").ask == "discount"


# What live runs showed

def approve(db, percent, status="approved"):
    db.execute("INSERT INTO outbox (key, kind, person, agent, origin, trace, floor, text, body, status, at) VALUES (?,'request_discount','acme/ann','x','{}',0,'wait','',?,?,?)",
               (f"d{percent}{status}", json.dumps({"percent": percent}), "done" if status == "approved" else "waiting", NOW))
    db.execute("INSERT INTO approvals (outbox, kind, company, person, terms, refs, status, asked_at) VALUES (1,'discount','acme','acme/ann',?,'{}',?,?)",
               (json.dumps([{"percent": percent, "product": "delivery-harness", "version": version(db)}]), status, NOW))


def version(db):
    return next(p["version"] for p in live_products(db, "conversation") if p["id"] == "delivery-harness")


def test_an_approved_discount_is_not_an_old_quote(db):
    products = live_products(db, "conversation")
    quote(db, "acme/ann", 1000)
    assert prices.changed_quotes(db, "acme/ann", products) == [("pilot", 1000, 2000, "USD")]
    approve(db, 50)
    assert prices.changed_quotes(db, "acme/ann", products) == [] and "acme/ann" not in prices.holding_old_quotes(db, products)
    quote(db, "acme/ann", 1200)
    assert prices.changed_quotes(db, "acme/ann", products)


def test_a_waiting_request_may_be_named_when_it_was_passed_on(db):
    products, handed = live_products(db, "conversation"), lambda s: "to the owner" in s
    def run(text):
        return prices.check(db, text, person="acme/ann", company="acme", products=products, handed=handed)
    said = "I passed your request for 10% off to the owner."
    assert run(said).ask == "discount"
    approve(db, 10, "waiting")
    assert run(said).ask is None and not run(said).wrong
    assert run("You get 10% off.").ask == "discount" and run("I passed your request for 20% off to the owner.").ask == "discount"
    assert run("I passed your request for 10% off to the owner, so the pilot is 1,800 USD.").wrong


@pytest.mark.parametrize("text, fine", [
    ("That is within your 1,900 USD written budget.", True), ("The pilot is 2,000 USD and your budget is 1,900 USD.", True),
    ("That is within your 1,700 USD budget.", False), ("That is 1,900 USD.", False), ("Your 1,000 USD budget is enough.", False),
    ("The pilot is 2,000 USD, and you sign pilots up to 1,900 USD yourself.", True), ("That is within the 1,900 USD you can approve.", True), ("It is inside your 1,900 USD limit.", True),
    ("You sign pilots up to 1,800 USD yourself.", False), ("You can approve the pilot at 1,900 USD.", False), ("You can sign the pilot now, it is 1,900 USD.", False)])
def test_their_own_budget_is_not_our_price(db, text, fine):
    db.execute("INSERT INTO messages (id, person, direction, text, at) VALUES ('in-1', 'acme/ann', 'in', 'Our budget is 1,900 USD, and mine alone 1,000 USD.', ?)", (NOW,))
    f = check(db, text)
    assert (not f.ask and not f.wrong) is fine


@pytest.mark.parametrize("text, amounts", [
    ("The pilot price stays as it is, and the call is on Wednesday 23 December 2026.", []), ("The price holds until December 31, 2026.", []), ("The price is from 2026-12-23.", []),
    ("The price is 2,000 from 23 December 2026.", [2000]), ("The price in May 1,900 was lower.", [1900]), ("The price is 2026.", [2026]), ("We may charge 25 for it.", [25])])
def test_a_date_beside_a_price_word_is_no_price(text, amounts):
    assert [value for *_, value, _ in prices._amounts(text)] == amounts
