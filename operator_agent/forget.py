"""Forget a person on request: their words and what we noted about them go, everywhere we keep them."""

from __future__ import annotations

import json
import re
import sqlite3

GONE = "[forgotten]"
KEPT = ["the person's id and a fingerprint of their address with their opt-out, so that we never write to them again",
        "the times, amounts, versions and costs of our own steps and messages, without their text"]
_KEEP_IN_TRACES = {"trigger", "agent_ref", "context", "usage", "skills_read", "outbox", "kind_of_row", "step", "by", "tell", "guard", "attempt", "kept"}


def _names(text: str, names: set[str]) -> bool:
    return any(re.search(rf"\b{re.escape(n)}\b", text, re.I) for n in names)


def forget(db: sqlite3.Connection, person: str, at: str) -> list[str]:
    """Remove the person's text from memory, messages, events, drafts, approvals, traces and the directory."""
    company = person.split("/")[0]
    row = db.execute("SELECT body FROM directory WHERE company = ?", (company,)).fetchone()
    card = json.loads(row["body"]) if row else {}
    names = {person, *(p["name"] for p in card.get("people", []) if p.get("id") == person and p.get("name"))}
    events = [r["seq"] for r in db.execute("SELECT seq FROM events WHERE person = ? OR person IS NULL AND company = ? AND type = 'new_prospect'", (person, company))]
    rows = [r["id"] for r in db.execute("SELECT id FROM outbox WHERE person = ?", (person,))]
    steps = []
    for t in db.execute("SELECT id, event, body FROM traces").fetchall():
        body = json.loads(t["body"])
        if t["event"] in events or body.get("outbox") in rows:
            steps.append(f"trace:{t['id']}")
            db.execute("UPDATE traces SET body = ? WHERE id = ?", (json.dumps({k: v for k, v in body.items() if k in _KEEP_IN_TRACES}), t["id"]))
    db.execute("UPDATE memory SET content = '', forgotten_at = ? WHERE subject = ? AND kind != 'optout'", (at, person))
    for s in steps:  # what this person told us about their company
        db.execute("UPDATE memory SET content = '', forgotten_at = ? WHERE source = ? AND scope = 'prospect' AND kind NOT IN ('optout', 'company_optout')", (at, s))
    for r in db.execute("SELECT id, content FROM memory WHERE subject = ? AND scope = 'prospect' AND kind != 'company_optout'", (company,)).fetchall():
        if _names(r["content"], names):  # a fact about the company that names them
            db.execute("UPDATE memory SET content = '', forgotten_at = ? WHERE id = ?", (at, r["id"]))
    db.execute("UPDATE messages SET text = ? WHERE person = ?", (GONE, person))
    for r in db.execute("SELECT id, text FROM outbox WHERE kind IN ('notice', 'report', 'call')").fetchall():
        if _names(r["text"], names):
            db.execute("UPDATE outbox SET text = ? WHERE id = ?", (GONE, r["id"]))
    for seq in events:
        body = json.loads(db.execute("SELECT body FROM events WHERE seq = ?", (seq,)).fetchone()["body"])
        db.execute("UPDATE events SET body = ? WHERE seq = ?", (json.dumps({k: body[k] for k in ("type", "at", "prospect", "origin", "outbox") if k in body}), seq))
    db.execute("UPDATE outbox SET text = ?, body = '{}' WHERE person = ? AND kind NOT IN ('pilot_order', 'call')", (GONE, person))
    db.execute("UPDATE approvals SET why = NULL, quoted = NULL, note = NULL WHERE person = ?", (person,))
    db.execute(f"UPDATE actions SET args = '{{}}' WHERE person = ? OR event IN ({','.join('?' * len(events))})", (person, *events))
    if row:
        body = {k: v for k, v in card.items() if k == "people" or not _names(str(v), names)}
        body["people"] = [p for p in body.get("people", []) if p.get("id") != person]
        db.execute("UPDATE directory SET body = ? WHERE company = ?", (json.dumps(body), company))
    return KEPT
