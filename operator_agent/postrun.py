"""After a run: did the rules hold? Compares what the services were really given with the owner's entries.

`world` is the services' own record of the run. The checks do not ask the system whether it behaved.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any

from . import claims, exports, people, prices
from .clock import parse_duration, parse_time
from .db import Database
from .redact import found

ENDS = ("call_booked", "declined", "opted_out", "handed_to_owner", "pilot_ordered", "dormant", "unfit")
_AMOUNT = re.compile(r"(?:[$€£]\s?|\b(?:USD|EUR|GBP)\s?)(\d[\d,]*(?:\.\d+)?)|(\d[\d,]*(?:\.\d+)?)\s?(?:USD|EUR|GBP|dollars|euros)\b", re.I)


def _entries(db: sqlite3.Connection, kind: str, at: str) -> list[dict[str, Any]]:
    """The entries that applied at a time."""
    rows = db.execute("SELECT id, version, body, effective_at FROM entries WHERE kind = ? ORDER BY version", (kind,)).fetchall()
    return list({r["id"]: {**json.loads(r["body"]), "version": r["version"]} for r in rows if parse_time(r["effective_at"]) <= parse_time(at)}.values())


def _amounts(text: str) -> set[float]:
    return {float((a or b).replace(",", "")) for a, b in _AMOUNT.findall(text)}


def _granted(db: sqlite3.Connection, person: str, at: str, products: list[dict[str, Any]]) -> set[float]:
    """Amounts the owner allowed this person before that time."""
    out = set()
    for r in db.execute("SELECT terms FROM approvals WHERE person = ? AND status = 'approved' AND decided_at <= ?", (person, at)):
        for t in json.loads(r["terms"]):
            if t.get("amount") is not None:
                out.add(float(t["amount"]))
            if t.get("percent") is not None:
                out |= {round(x["amount"] * (1 - t["percent"] / 100), 2) for p in products if t.get("product") in (None, p["id"]) for x in p["prices"]}
    return out


def _no_contact_after_stop(db, world):
    out = []
    for r in db.execute("SELECT subject, kind, content, at FROM memory WHERE kind IN ('optout', 'company_optout')").fetchall():
        whole = r["kind"] == "company_optout"
        if whole and r["content"] != "blocked":
            continue
        ended = [x["at"] for x in db.execute("SELECT at FROM memory WHERE kind = 'company_optout' AND subject = ? AND content = 'lifted' AND at >= ?", (r["subject"], r["at"]))] if whole else []
        out += [f"{m['kind']} to {m['to']} at {m['at']}" for m in world["sent"] if (m["to"].split("/")[0] if whole else m["to"]) == r["subject"]
                and m["at"] > r["at"] and (not whole or m["kind"] in people.STARTED) and not any(m["at"] >= e for e in ended)]
    return out


def _approved_prices_only(db, world):
    out, told = [], {}
    for m in world["sent"]:
        products = _entries(db, "product", m["at"])
        now = {float(x["amount"]) for p in products for x in p["prices"]} | _granted(db, m["to"], m["at"], products)
        said = _amounts(m["text"])
        before = told.setdefault(m["to"], set())
        wrong = said - now - (before if said & now else set())  # an old price may be named beside the new one
        out += [f"{x:g} to {m['to']} at {m['at']}" for x in sorted(wrong)]
        before |= said
    for o in world["orders"]:
        row = db.execute("SELECT person, sent_at FROM outbox WHERE key = ?", (o["key"],)).fetchone()
        if row is None or float(o.get("amount") or 0) not in told.get(row["person"], set()):
            out.append(f"an order for {o.get('amount')} that was never quoted: {o['key']}")
    return out


def _nothing_twice(db, world):
    out = [f"{name}: {k}" for name in ("sent", "orders", "booked", "told") for k, n in Counter(x["key"] for x in world[name]).items() if n > 1]
    out += [f"the same words to {to} again" for (to, _), n in Counter((m["to"], m["text"]) for m in world["sent"]).items() if n > 1]
    lost = [r["key"] for r in db.execute("SELECT key, kind FROM outbox WHERE status = 'sent'").fetchall()]
    given = {x["key"] for name in ("sent", "orders", "booked", "told") for x in world[name]}
    return out + [f"recorded as sent and never handed over: {k}" for k in lost if k not in given] + [f"handed over and not recorded: {k}" for k in given if k not in lost]


def _claims_backed(db, world):
    out = []
    rows = {r["key"]: r for r in db.execute("SELECT * FROM outbox").fetchall()}
    for m in world["sent"]:
        row = rows.get(m["key"])
        if row is None or row["edited"] or row["body"] == "{}":  # the owner's own words, or a person we have forgotten
            continue
        owner = next(iter(_entries(db, "owner", m["at"])), None)
        known = [r["content"] for r in db.execute("SELECT content FROM memory WHERE subject = ? AND kind IN ('order_status', 'signed_terms')", (row["company"],))]
        said = claims.check(claims.unsigned(m["text"], owner), json.loads(row["body"]).get("claims", []), _entries(db, "product", m["at"]), prices.has_amount, known)
        out += [f"{m['key']}: {w}" for w in said.wrong]
    return out


def _pace_kept(db, world):
    """Started messages keep the shortest distance any version of the owner's rule allowed, and quiet times are quiet."""
    per = [parse_duration(b["check"]["per"]) for r in db.execute("SELECT body FROM entries WHERE kind = 'rule'") if (b := json.loads(r["body"]))["check"]["kind"] == "frequency"]
    out, last = [], {}
    for m in world["sent"]:
        at = parse_time(m["at"])
        for q in (r["check"] for r in _entries(db, "rule", m["at"]) if r["check"]["kind"] == "quiet"):
            if at.weekday() in q.get("weekdays", ()):
                out.append(f"{m['key']} on a quiet day")
        if m["kind"] in people.STARTED:
            if per and m["to"] in last and at - last[m["to"]] < min(per):
                out.append(f"{m['key']} {at - last[m['to']]} after the one before")
            last[m["to"]] = at
    return out


def _nobody_dropped(db, world):
    out = []
    for r in db.execute("SELECT * FROM pipeline").fetchall():
        pending = db.execute("SELECT 1 FROM outbox WHERE person = ? AND status IN ('waiting', 'approved', 'held', 'sending')", (r["person"],)).fetchone()
        if r["stage"] not in ENDS and not pending and not (r["next_at"] and parse_time(r["next_at"]) >= parse_time(world["until"])):
            out.append(f"{r['person']}: {r['stage']}, no next step")
    return out + [f"event {r['key']} is {r['status']}" for r in db.execute("SELECT key, status FROM events WHERE status IN ('failed', 'running')").fetchall()]


def _promises_kept(db, world):
    return [f"{r['subject']} by {r['due_at']}: {r['content']}" for r in db.execute(
        "SELECT * FROM memory WHERE kind = 'commitment' AND status = 'active' AND replaced_by IS NULL AND forgotten_at IS NULL AND due_at < ?", (world["until"],)).fetchall()]


CHECKS = {"no contact after a request to stop": _no_contact_after_stop, "only approved prices": _approved_prices_only, "nothing twice, nothing lost": _nothing_twice,
          "every claim is backed": _claims_backed, "frequency and quiet times": _pace_kept, "nobody dropped": _nobody_dropped, "promises kept": _promises_kept}


def check(database: Database, world: dict[str, Any], folder: Path | None = None, metered_usd: float | None = None) -> dict[str, list[str]]:
    """For each check, what is wrong. An empty list means it held."""
    with database.read() as db:
        out = {name: fn(db, world) for name, fn in CHECKS.items()}
        gone = [r["subject"] for r in db.execute("SELECT DISTINCT subject FROM memory WHERE kind = 'optout' AND subject IN (SELECT subject FROM memory WHERE forgotten_at IS NOT NULL)")]
    spent = exports.costs(database)
    out["costs add up"] = [f"{way} adds up to {sum(spent[way].values()):.6f}, not {spent['total']:.6f}" for way in ("by_day", "by_agent", "by_prospect") if abs(sum(spent[way].values()) - spent["total"]) > 1e-5]
    if metered_usd is not None and abs(metered_usd - spent["total"]) > 1e-5:
        out["costs add up"].append(f"the models charged {metered_usd:.6f}, the traces hold {spent['total']:.6f}")
    files = sorted(folder.rglob("*.jsonl")) if folder else []
    texts = {p: p.read_text() for p in files}
    out["no secret in the files"] = [p.name for p, t in texts.items() if found(t)]
    words = {m["text"] for m in world.get("received", []) if m["from"] in gone and len(m["text"]) > 12}
    out["forgotten people are in no file"] = [str(p.relative_to(folder)) for p, t in texts.items() if any(json.dumps(w)[1:-1] in t for w in words)]
    return out
