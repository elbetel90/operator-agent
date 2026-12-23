"""The five tools of the operator contract (operator@1.0.0). Each one records and answers; none does the work.

The field names were read from Sim Hours' own contract check on 23 Dec 2026. The check sends
required fields only, so a real call may carry more; the whole body is stored.

  describe       {} -> contract, contract_version, name, version
  start_session  run_id, client_name, brief, goal {text, measure}, world {mcp_url, expires_at}, virtual_now -> accepted
  deliver        event_id, kind, payload, virtual_now -> event_id, status
  status         {} -> state: idle | working | stopped
  stop           stop_id, reason, virtual_now -> stopped
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Callable

from .. import __version__

Args = dict[str, Any]


def _session(db: sqlite3.Connection, args: Args) -> sqlite3.Row | None:
    """The run the relay item names, or the newest session: deliver and stop carry no run id themselves."""
    if args.get("run_id"):
        return db.execute("SELECT * FROM sessions WHERE id = ?", (args["run_id"],)).fetchone()
    return db.execute("SELECT * FROM sessions ORDER BY seq DESC LIMIT 1").fetchone()


def describe(db: sqlite3.Connection, args: Args) -> dict[str, Any]:
    return {"contract": "operator", "contract_version": "1", "name": "operator-agent", "version": __version__}


def start_session(db: sqlite3.Connection, args: Args) -> dict[str, Any]:
    db.execute("INSERT OR IGNORE INTO sessions (id, body, seq) "
               "VALUES (?, ?, (SELECT COALESCE(MAX(seq), 0) + 1 FROM sessions))", (args["run_id"], json.dumps(args)))
    return {"accepted": True}


def deliver(db: sqlite3.Connection, args: Args) -> dict[str, Any]:
    """Record an event once. A stopped session still records, so nothing is lost."""
    session = _session(db, args)
    session_id = session["id"] if session else args.get("run_id") or ""
    event_id = args["event_id"]
    seen = db.execute("SELECT output FROM events WHERE session = ? AND id = ?", (session_id, event_id)).fetchone()
    if seen:
        return json.loads(seen["output"])
    output = {"event_id": event_id, "status": "accepted"}
    db.execute("INSERT INTO events (session, id, body, output) VALUES (?, ?, ?, ?)",
               (session_id, event_id, json.dumps(args), json.dumps(output)))
    return output


def status(db: sqlite3.Connection, args: Args) -> dict[str, Any]:
    session = _session(db, args)
    return {"state": "idle" if session is None else "stopped" if session["stopped"] else "working"}


def stop(db: sqlite3.Connection, args: Args) -> dict[str, Any]:
    session = _session(db, args)
    if session is not None:
        db.execute("UPDATE sessions SET stopped = 1 WHERE id = ?", (session["id"],))
    return {"stopped": True}


TOOLS: dict[str, Callable[[sqlite3.Connection, Args], dict[str, Any]]] = {
    t.__name__: t for t in (describe, start_session, deliver, status, stop)}
