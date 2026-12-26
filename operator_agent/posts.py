"""Public posts: one text for everybody who follows us, and about nobody by name.

There are none until the owner has a rule about them and a page is connected. What stands in public stays there,
so a post holds no price and no name, and rests on evidence.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime
from typing import Any

from . import claims, events, lead, prices
from .clock import parse_duration, parse_time
from .registry import store

LONGEST = 1500  # characters


def _limits(db: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every rule about posts holds, so the strictest one counts."""
    return [r["check"] for r in store.entries(db, "rule") if r["check"]["kind"] == "post"]


def shown(db: sqlite3.Connection) -> list[dict[str, Any]]:
    """What there is to post about: products on sale with evidence, whose entry lets the writer of posts use them."""
    return sorted((p for p in store.live_products(db, events.route(db, "post_due") or "") if p["evidence"]), key=lambda p: p["id"])


def begin(db: sqlite3.Connection, now: datetime, at: str) -> str | None:
    """Start the next post when the rules allow one and the owner's people have been asked."""
    limits, products = _limits(db), shown(db)
    if not limits or not products or lead.not_ready(db, now):
        return None
    before = [parse_time(r["at"]) for r in db.execute("SELECT at FROM events WHERE type = 'post_due' ORDER BY seq")]
    if len(before) >= min(x["most"] for x in limits) or before and before[-1] + max(parse_duration(x["every"]) for x in limits) > now:
        return None
    key = f"post_due|{len(before) + 1}"
    events.ingest(db, {"type": "post_due", "key": key, "number": len(before) + 1, "note": f"Write about {products[len(before) % len(products)]['id']}."}, at)
    return key


def about(db: sqlite3.Connection, number: int) -> str | None:
    """The products take turns."""
    products = shown(db)
    return products[(number - 1) % len(products)]["id"] if products else None


def _names(db: sqlite3.Connection) -> set[str]:
    out = set()
    for r in db.execute("SELECT company, body FROM directory"):
        card = json.loads(r["body"])
        out |= {str(card.get("name") or ""), *(str(p.get("name") or "") for p in card.get("people", []))}
    return {n for n in out if len(n) > 2}


def faults(db: sqlite3.Connection, text: str, cited: list[str], product: dict[str, Any] | None) -> tuple[list[str], list[str]]:
    """What must not stand in public, and the evidence the text rests on."""
    said = claims.check(text, cited, [product] if product else [])
    wrong = list(said.wrong)
    if not (product and claims.shows(text, product)) and not wrong:  # to name evidence is not to say what it shows
        wrong.append("say one thing that the evidence shows")
    if prices.has_amount(text):
        wrong.append("leave the price out: it may change, and the post stays")
    if named := sorted(n for n in _names(db) if re.search(rf"\b{re.escape(n)}\b", text)):
        wrong.append(f"name no prospect or customer: {', '.join(named)}")
    if made := claims.promises(text):
        wrong.append(f"promise nothing in public: \"{made[0]}\"")
    if len(text) > LONGEST:
        wrong.append(f"keep it under {LONGEST} characters")
    return wrong, said.used
