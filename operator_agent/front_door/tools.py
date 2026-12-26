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
from ..mcp import safe
from .store import silent_for

Args = dict[str, Any]
WORKER = "worker"
SILENT_S = 600  # one step with a slow model may take minutes; the supervisor replaces a worker that is silent for this long


def _session(db: sqlite3.Connection, args: Args) -> sqlite3.Row | None:
    """The run the relay item names. Without a name: the newest session with a world we can call, so that a
    contract check, which sends a made-up address, does not take over a real run."""
    if args.get("run_id"):
        return db.execute("SELECT * FROM sessions WHERE id = ?", (args["run_id"],)).fetchone()
    return newest(db) or db.execute("SELECT * FROM sessions ORDER BY seq DESC LIMIT 1").fetchone()


def newest(db: sqlite3.Connection) -> sqlite3.Row | None:
    """The newest session whose world has a real address."""
    return next((r for r in db.execute("SELECT * FROM sessions ORDER BY seq DESC").fetchall() if reachable(json.loads(r["body"]))), None)


def reachable(body: Args) -> bool:
    """Some address in what the session said about its world can be called."""
    world = body.get("world") if isinstance(body.get("world"), dict) else {}
    parts = [world, *(v for v in [*world.values(), body.get("mcp")] if isinstance(v, dict))]
    return any(safe(v) for p in parts for v in p.values())


def describe(db: sqlite3.Connection, args: Args) -> dict[str, Any]:
    return {"contract": "operator", "contract_version": "1", "name": "operator-agent", "version": __version__}


def start_session(db: sqlite3.Connection, args: Args) -> dict[str, Any]:
    # The same run again may bring a new token, so its body is taken over. A stopped run stays stopped.
    db.execute("INSERT INTO sessions (id, body, seq) VALUES (?, ?, (SELECT COALESCE(MAX(seq), 0) + 1 FROM sessions)) "
               "ON CONFLICT (id) DO UPDATE SET body = excluded.body", (args["run_id"], json.dumps(args)))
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
    """From the stop switch and the worker's last sign of life. No model is asked. A silent worker is not working."""
    session, quiet = _session(db, args), silent_for(db, WORKER)
    alive = quiet is not None and quiet <= SILENT_S
    return {"state": "idle" if session is None else "stopped" if session["stopped"] else "working" if alive else "idle"}


def stop(db: sqlite3.Connection, args: Args) -> dict[str, Any]:
    """Without a run's name every run is stopped: one stop too many can be undone by the owner, one too few cannot."""
    named = args.get("run_id")
    for r in db.execute("SELECT id FROM sessions WHERE id = ? OR ? IS NULL", (named, named)).fetchall():
        db.execute("UPDATE sessions SET stopped = 1 WHERE id = ?", (r["id"],))
        db.execute("INSERT OR IGNORE INTO stops (session, id, reason, at) VALUES (?,?,?,?)", (r["id"], str(args.get("stop_id") or "stop"), args.get("reason"), args.get("virtual_now")))
    return {"stopped": True}


TOOLS: dict[str, Callable[[sqlite3.Connection, Args], dict[str, Any]]] = {
    t.__name__: t for t in (describe, start_session, deliver, status, stop)}
