"""The price guard. Every amount in a message must be the current price for what it is quoted for.

A right number for the wrong thing is still wrong: an old price of one item can equal today's
price of another. What the guard cannot place, it does not allow; the owner decides.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .clock import parse_time

_NUMBER = r"\d[\d,]*(?:\.\d+)?"
_SIGNS = {"$": "USD", "€": "EUR", "£": "GBP", "dollar": "USD", "buck": "USD", "euro": "EUR", "pound": "GBP"}
_CODES = r"USD|EUR|GBP|CHF|CAD|AUD|ETB|KES"
_AMOUNT = re.compile(
    rf"(?:(?P<sign>[$€£])|\b(?P<code>{_CODES}))\s?(?P<a>{_NUMBER})(?P<ka>\s?k\b)?"
    rf"|(?<![\w.,])(?P<b>{_NUMBER})(?P<kb>\s?k)?\s?(?:(?P<code2>{_CODES})\b|(?P<word>dollar|buck|euro|pound)s?\b|(?P<sign2>[€£$]))", re.I)
_PRICE_WORD = re.compile(r"\b(?:prices?|priced|costs?|charges?|fees?|pay|quoted?|rate)\b", re.I)
_BARE = re.compile(rf"(?<![\w.,%])(?P<n>{_NUMBER})(?P<k>\s?k\b)?(?!\s?(?:%|per\s?cent|of\s+\d|days?|weeks?|hours?|minutes?|people|cases?|requests?|changes?|words?|\w*:\d|am\b|pm\b))", re.I)
_MONTH = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
_DATE = re.compile(rf"\b\d{{4}}-\d\d-\d\d\b|\b(?:[12]?\d|3[01])(?:st|nd|rd|th)? (?:of )?{_MONTH}\b(?:,? 20\d\d\b)?|\b{_MONTH} (?:[12]?\d|3[01])\b(?!,\d)(?:,? 20\d\d\b)?", re.I)
_PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s?(?:%|per\s?cent\b)", re.I)
_LOWER = re.compile(r"\b(?:off|discount\w*|reduc\w+|lower|less|cheaper|rebate|cut)\b", re.I)
_FORMER = re.compile(r"\b(?:not|no longer|was|earlier|before|previous\w*|old|instead of|(?:come|came|gone|went) down|down from|lowered|dropped|fell|changed|replaced?|reduced)\b", re.I)
_IN_WORDS = re.compile(r"\b(?:hundred|thousand|grand|half[- ]price|half off|for free|free of charge|no charge|waive\w*)\b", re.I)
_SENTENCES = re.compile(r"[;!?\n]+|\.(?:\s|$)")


@dataclass
class Findings:
    wrong: list[str] = field(default_factory=list)  # send the draft back
    ask: str | None = None  # the owner has to decide: discount, honour_old_quote or unclear_price
    why: str = ""
    terms: list[dict[str, Any]] = field(default_factory=list)  # what the owner would be allowing
    quotes: list[dict[str, Any]] = field(default_factory=list)  # every amount, with what it is for

    @property
    def priced(self) -> bool:
        return bool(self.quotes or self.ask or self.wrong)

    def need(self, kind: str, why: str, terms: dict[str, Any] | None = None) -> None:
        order = ("discount", "honour_old_quote", "unclear_price")
        if self.ask is None or order.index(kind) < order.index(self.ask):
            self.ask, self.why = kind, why
        if terms:
            self.terms.append(terms)


def _value(number: str, thousands: str | None) -> float:
    return float(number.replace(",", "")) * (1000 if thousands else 1)


def _amounts(sentence: str) -> list[tuple[int, int, float, str | None]]:
    """Start, end, value and currency of each amount."""
    found = []
    for m in _AMOUNT.finditer(sentence):
        mark = (m["code"] or m["code2"] or "").upper() or _SIGNS[(m["sign"] or m["sign2"] or m["word"]).lower()]
        found.append((m.start(), m.end(), _value(m["a"] or m["b"], m["ka"] or m["kb"]), mark))
    if _PRICE_WORD.search(sentence):  # "the price is 2,000" has no currency but is a price all the same
        for m in _BARE.finditer(_DATE.sub(lambda d: " " * len(d[0]), sentence)):  # a day in the calendar is no price
            if not any(a <= m.start() < b for a, b, *_ in found) and _value(m["n"], m["k"]) >= 20:
                found.append((m.start(), m.end(), _value(m["n"], m["k"]), None))
    return sorted(found)


def has_amount(sentence: str) -> bool:
    return bool(_amounts(sentence))


def _named(sentence: str, products: list[dict[str, Any]]) -> list[tuple[int, int, str, str]]:
    """Where the sentence names something with a price. Longer phrases win, so 'after the pilot' is not 'pilot'."""
    phrases: dict[str, tuple[str, str]] = {}
    for p in products:  # the prospect's own product comes first and keeps a shared word
        for x in p["prices"]:
            for w in x["words"]:
                phrases.setdefault(w.lower(), (p["id"], x["purpose"]))
    left, found = sentence.lower(), []
    for w in sorted(phrases, key=len, reverse=True):
        for m in list(re.finditer(rf"\b{re.escape(w)}s?\b", left)):
            found.append((m.start(), m.end(), *phrases[w]))
            left = left[:m.start()] + "\0" * (m.end() - m.start()) + left[m.end():]
    return found


def meant(products: list[dict[str, Any]], text: str) -> str | None:
    """The one product these words name: by its name, its id or the words for its prices. None when they name none, or several."""
    left, found = " ".join(text.lower().split()), set()
    phrases = {w.lower(): p["id"] for p in products for w in (*(w for x in p["prices"] for w in x["words"]), p["name"], p["id"], p["id"].replace("-", " "))}
    for w in sorted(phrases, key=len, reverse=True):  # "pilot add-on" is not "pilot"
        rest = re.sub(rf"\b{re.escape(w)}s?\b", "\0", left)
        if rest != left:
            found.add(phrases[w])
            left = rest
    return found.pop() if len(found) == 1 else None


def quoted_before(db: sqlite3.Connection, person: str | None) -> list[dict[str, Any]]:
    """Amounts we really sent to this person, newest first. What a prospect says we quoted is not a quote."""
    rows = db.execute("SELECT quotes FROM outbox WHERE person = ? AND status = 'sent' AND kind != 'pilot_order' ORDER BY id DESC", (person,))
    return [q for r in rows for q in json.loads(r["quotes"])]


def news(db: sqlite3.Connection, person: str | None, quotes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The amounts of a message that this person has not had from us as the last word on that price."""
    last: dict[Any, Any] = {}
    for q in quoted_before(db, person):
        last.setdefault((q["product"], q["purpose"]), q["amount"])
    out: list[dict[str, Any]] = []
    for q in quotes:
        if last.get((q["product"], q["purpose"])) != q["amount"]:
            out.append(q)
    return out


def _allowed(db: sqlite3.Connection, person: str | None, products: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Terms the owner approved for this one person, while the product entry is still the version it was."""
    now = {p["id"]: p["version"] for p in products}
    rows = db.execute("SELECT terms FROM approvals WHERE person = ? AND status = 'approved'", (person,))
    return [t for r in rows for t in json.loads(r["terms"]) if t.get("product") is None or now.get(t["product"]) == t.get("version")]


def discounts(db: sqlite3.Connection, person: str | None, company: str | None, products: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What the owner took off for this person: from the product entry, or by approving a request."""
    return [d for p in products for d in p["discounts"] if d["prospect"] in (person, company)] + \
           [{"percent": t["percent"], "purpose": t.get("purpose")} for t in _allowed(db, person, products) if t.get("percent")]


def _less(price: dict[str, Any], deals: list[dict[str, Any]]) -> list[float]:
    return [round(price["amount"] * (1 - d["percent"] / 100), 2) for d in deals if d["purpose"] in (None, price["purpose"])]


def asked_for(db: sqlite3.Connection, person: str | None) -> list[float]:
    """The reductions this person's request to the owner is about, while it waits."""
    rows = db.execute("SELECT body FROM outbox WHERE person = ? AND kind = 'request_discount' AND status = 'waiting'", (person,))
    return [json.loads(r["body"])["percent"] for r in rows]


def said_no(db: sqlite3.Connection, person: str | None, percent: float) -> bool:
    """The owner refused as much or less for them before, or refused something and they have not written since."""
    rows = db.execute("SELECT o.body, a.decided_at FROM approvals a JOIN outbox o ON o.id = a.outbox WHERE o.person = ? AND o.kind = 'request_discount' AND a.status = 'refused'", (person,)).fetchall()
    heard = max((parse_time(r["at"]) for r in db.execute("SELECT at FROM messages WHERE person = ? AND direction = 'in'", (person,))), default=None)
    return any(percent >= json.loads(r["body"])["percent"] or heard is None or heard <= parse_time(r["decided_at"]) for r in rows)


_DECIDE = r"(?:sign|approve|authori[sz]e|decide|spend)"
_LIMIT_BEFORE = re.compile(rf"\byou\b[^,;:]{{0,40}}\b{_DECIDE}\b[^,;:]{{0,40}}\b(?:up to|under|below|within)\s*$", re.I)
_LIMIT_AFTER = re.compile(rf"\s*(?:that |which )?you (?:can |may )?{_DECIDE}\b", re.I)
_LIMIT_WORD = re.compile(r"\s*(?:\w+[ -])?(?:limit|authority|approval)\b", re.I)


def _is_their_limit(before: str, after: str) -> bool:
    """"You sign up to 5,000 USD yourself", "the 5,000 USD you can approve", "your 5,000 USD limit"."""
    return bool(_LIMIT_BEFORE.search(before) or _LIMIT_AFTER.match(after) or re.search(r"\byour\s*$", before, re.I) and _LIMIT_WORD.match(after))


def _their_budget(db: sqlite3.Connection, person: str | None, sentence: str, start: int, end: int, value: float, lowest: float) -> bool:
    """"Your 1,900 USD budget", or what they may sign for, when they told us that number. Below our lowest price it could pass for an offer, so it does not count."""
    near = sentence[max(0, start - 25):end + 25]
    if value < lowest or not (re.search(r"\byour\b.*\bbudget\b", near, re.I) or _is_their_limit(sentence[:start], sentence[end:])):
        return False
    said = db.execute("SELECT text FROM messages WHERE person = ? AND direction = 'in'", (person,))
    return any(value == x for r in said for s in _SENTENCES.split(r["text"]) for _, _, x, _ in _amounts(s))


def _price_named_nearby(products: list[dict[str, Any]], text: str, value: float, currency: str | None) -> tuple[str, str] | None:
    """What a bare amount is for, when it is exactly a price in force, of one thing only, and another sentence names that thing."""
    fits = [(p["id"], x["purpose"]) for p in products for x in p["prices"] if x["amount"] == value and currency in (None, x["currency"])]
    return fits[0] if len(fits) == 1 and {n[2:] for s in _SENTENCES.split(text) for n in _named(s, products)} == {fits[0]} else None


def check(db: sqlite3.Connection, text: str, *, person: str | None, company: str | None,
          products: list[dict[str, Any]], handed: Callable[[str], Any] = lambda s: False) -> Findings:
    """`handed` says whether a sentence tells them that the owner has their request and has not decided, or that it is not given."""
    out, before, allowed = Findings(), quoted_before(db, person), _allowed(db, person, products)
    deals, asked = discounts(db, person, company, products), asked_for(db, person)
    lowest = min((v for p in products[:1] for x in p["prices"] for v in [x["amount"], *_less(x, deals)]), default=0)  # their own product comes first
    by_id = {p["id"]: p for p in products}
    stated = {value for s in _SENTENCES.split(text) for *_, value, _ in _amounts(s)}
    for sentence in _SENTENCES.split(text):
        named, amounts = _named(sentence, products), _amounts(sentence)
        things = {n[2:] for n in named}
        offs = [float(x) for x in _PERCENT.findall(sentence)] if _LOWER.search(sentence) else []
        new_offs = [x for x in offs if x not in [d["percent"] for d in deals] and not (x in asked and handed(sentence))]
        for x in new_offs:
            out.need("discount", f"{x:g}% off is not approved for this prospect", {"percent": x, **_tag(by_id, things)})
        if _IN_WORDS.search(sentence):
            out.need("unclear_price", "a price or a reduction is written in words")
        for start, end, value, currency in amounts:
            if _their_budget(db, person, sentence, start, end, value, lowest):
                continue
            if not named and (known := _price_named_nearby(products, text, value, currency)):
                out.quotes.append({"product": known[0], "purpose": known[1], "amount": value, "version": by_id[known[0]]["version"]})
                continue
            if not named or len(things) > 1 and len(amounts) < len(things):
                out.need("unclear_price", f"it is not clear what {value:g} is for")
                out.quotes.append({"amount": value, "purpose": None, "product": None})
                continue
            _, _, product, purpose = min(named, key=lambda n: max(n[0] - end, start - n[1]))
            price = next(x for x in by_id[product]["prices"] if x["purpose"] == purpose)
            if (value > price["amount"] and price["amount"] in stated and _FORMER.search(sentence)
                    and any((q["product"], q["purpose"], q["amount"]) == (product, purpose, value) for q in before)):
                continue  # "it was 2,000 and is now 1,600": a higher price they had from us, named as the old one
            quote = {"product": product, "purpose": purpose, "amount": value, "version": by_id[product]["version"]}
            out.quotes.append(quote)
            if currency and currency != price["currency"]:
                out.wrong.append(f"{value:g} {currency} for {purpose}: the price is in {price['currency']}")
            elif value == price["amount"] or value in _less(price, deals):
                pass
            elif any((t.get("product"), t.get("purpose"), t.get("amount")) == (product, purpose, value) for t in allowed):
                pass
            elif any(value == round(price["amount"] * (1 - x / 100), 2) for x in new_offs):
                out.terms.append(quote)
            elif value < price["amount"] and any((q["product"], q["purpose"], q["amount"]) == (product, purpose, value) for q in before):
                out.need("honour_old_quote", f"we quoted {value:g} for {purpose}; it is now {price['amount']:g}", quote)
            else:
                out.wrong.append(f"{value:g} is not the current price for {purpose}, which is {price['amount']:g} {price['currency']}")
    return out


def _tag(by_id: dict[str, dict[str, Any]], things: set[tuple[str, str]]) -> dict[str, Any]:
    if len(things) != 1:
        return {}
    product, purpose = next(iter(things))
    return {"product": product, "purpose": purpose, "version": by_id[product]["version"]}


def changed_quotes(db: sqlite3.Connection, person: str | None, products: list[dict[str, Any]]) -> list[tuple[str, float, float, str]]:
    """What this person was last quoted that is no longer the price: purpose, then, now, currency."""
    out, seen, allowed = [], set(), _allowed(db, person, products)
    deals = discounts(db, person, person.split("/")[0] if person else None, products)
    now = {(p["id"], x["purpose"]): x for p in products for x in p["prices"]}
    for q in quoted_before(db, person):
        name = (q["product"], q["purpose"])
        if name in now and name not in seen:
            seen.add(name)
            kept = any((t.get("product"), t.get("purpose"), t.get("amount")) == (*name, q["amount"]) for t in allowed)  # the owner honours it
            if q["amount"] not in (now[name]["amount"], *_less(now[name], deals)) and not kept:
                out.append((q["purpose"], q["amount"], now[name]["amount"], now[name]["currency"]))
    return out


def holding_old_quotes(db: sqlite3.Connection, products: list[dict[str, Any]]) -> dict[str, list[tuple[str, float, float, str]]]:
    """Everyone whose last quote is no longer the price."""
    people = [r["person"] for r in db.execute("SELECT DISTINCT person FROM outbox WHERE status = 'sent' AND quotes != '[]' AND person IS NOT NULL ORDER BY person")]
    return {p: old for p in people if (old := changed_quotes(db, p, products))}
