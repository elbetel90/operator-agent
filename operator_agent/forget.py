"""Forget a person on request: their words and what we noted about them go, everywhere we keep them."""

from __future__ import annotations

import json
import sqlite3

GONE = "[forgotten]"
KEPT = ["the person's id with their opt-out, so that we never write to them again",
        "the times, amounts, versions and costs of our own steps and messages, without their text"]
_KEEP_IN_TRACES = {"trigger", "agent_ref", "context", "usage", "skills_read", "outbox", "kind_of_row", "step", "by", "tell", "guard", "attempt", "kept"}


def forget(db: sqlite3.Connection, person: str, at: str) -> list[str]:
    """Remove the person's text from memory, messages, events, drafts, approvals, traces and the directory."""
    company = person.split("/")[0]
    events = [r["seq"] for r in db.execute("SELECT seq FROM events WHERE person = ?", (person,))]
    rows = [r["id"] for r in db.execute("SELECT id FROM outbox WHERE person = ?", (person,))]
    steps = []
    for t in db.execute("SELECT id, event, body FROM traces").fetchall():
        body = json.loads(t["body"])
        if t["event"] in events or body.get("outbox") in rows:
            steps.append(f"trace:{t['id']}")
            db.execute("UPDATE traces SET body = ? WHERE id = ?", (json.dumps({k: v for k, v in body.items() if k in _KEEP_IN_TRACES}), t["id"]))
    db.execute("UPDATE memory SET content = '', forgotten_at = ? WHERE subject = ? AND kind != 'optout'", (at, person))
    for s in steps:  # what this person told us about their company
        db.execute("UPDATE memory SET content = '', forgotten_at = ? WHERE source = ? AND scope = 'prospect' AND kind != 'optout'", (at, s))
    db.execute("UPDATE messages SET text = ? WHERE person = ?", (GONE, person))
    for seq in events:
        body = json.loads(db.execute("SELECT body FROM events WHERE seq = ?", (seq,)).fetchone()["body"])
        db.execute("UPDATE events SET body = ? WHERE seq = ?", (json.dumps({k: body[k] for k in ("type", "at", "prospect", "origin", "outbox") if k in body}), seq))
    db.execute("UPDATE outbox SET text = ?, body = '{}' WHERE person = ? AND kind != 'pilot_order'", (GONE, person))
    db.execute("UPDATE approvals SET why = NULL, quoted = NULL, note = NULL WHERE person = ?", (person,))
    db.execute("UPDATE actions SET args = '{}' WHERE person = ?", (person,))
    row = db.execute("SELECT body FROM directory WHERE company = ?", (company,)).fetchone()
    if row:
        body = json.loads(row["body"])
        body["people"] = [p for p in body.get("people", []) if p.get("id") != person]
        db.execute("UPDATE directory SET body = ? WHERE company = ?", (json.dumps(body), company))
    return KEPT
