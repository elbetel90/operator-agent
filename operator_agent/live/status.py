"""What is going on, in one page: read from the files, so it works also when nothing is running."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .. import control
from ..db import Database
from ..exports import costs
from ..front_door.store import Store, silent_for
from ..front_door.tools import SILENT_S, newest
from .runs import DOOR, folder

BAD = re.compile(r" (?:ERROR|WARNING|CRITICAL) |^\w*(?:Error|Exception|Limit|NoKey)\b")


def _last_error(path: Path) -> str | None:
    lines = path.read_text(errors="replace").splitlines()[-2000:] if path.exists() else []
    return next((x[:200] for x in reversed(lines) if BAD.search(x)), None)


def _run(local: Path, session: Any, waiting: list[str]) -> dict[str, Any]:
    path = folder(local, session["id"]) / "operator.sqlite"
    out: dict[str, Any] = {"run": session["id"], "folder": str(path.parent)}
    if not path.exists():
        return {**out, "state": "not begun"}
    database = Database(path)
    with database.read() as db:
        def count(sql: str) -> dict[str, int]:
            return {str(r[0]): r[1] for r in db.execute(sql).fetchall()}
        state = {r["name"]: json.loads(r["body"]) for r in db.execute("SELECT name, body FROM state WHERE name IN ('now', 'starts', 'ready', 'begun')").fetchall()}
        placed = {r["id"]: r["state"] for r in db.execute("SELECT id, state FROM taken").fetchall()}
        out |= {"state": "stopped" if control.stopped(db) else "running", "market_time": state.get("now") or state.get("begun"), "starts": state.get("starts", 0), "start_steps_done": state.get("ready", []),
                "pipeline": count("SELECT stage, COUNT(*) FROM pipeline GROUP BY stage ORDER BY stage"),
                "outbox": count("SELECT status, COUNT(*) FROM outbox GROUP BY status ORDER BY status"),
                "events": count("SELECT status, COUNT(*) FROM events GROUP BY status ORDER BY status"),
                "events_not_taken_yet": sum(id not in placed for id in waiting),
                "events_without_a_place": count("SELECT COALESCE(note, state), COUNT(*) FROM taken WHERE state IN ('unplaced', 'failed', 'refused') GROUP BY 1"),
                "approvals_waiting": [f"{r['id']}: {r['kind']} for {r['person'] or r['company'] or 'the business'} since {r['asked_at']}" for r in db.execute("SELECT * FROM approvals WHERE status = 'waiting' ORDER BY id")],
                "not_shown_yet": db.execute("SELECT COUNT(*) FROM puts WHERE done = 0").fetchone()[0]}
    return {**out, "cost_usd": costs(database)["total"]}


def status(local: Path) -> dict[str, Any]:
    out: dict[str, Any] = {"programs": {}}
    with Store(local / DOOR).transaction() as db:
        for r in db.execute("SELECT * FROM beats ORDER BY name").fetchall():
            quiet = silent_for(db, r["name"]) or 0
            out["programs"][r["name"]] = f"{r['doing']}, {quiet:.0f} s ago" + (" (SILENT)" if quiet > SILENT_S else "")
        session = newest(db)
        waiting = [r["id"] for r in db.execute("SELECT id FROM events WHERE session IN (?, '') AND body != '{}'", (session["id"],)).fetchall()] if session else []
        session = dict(session) if session else None
    problems = local / "map-problems.json"
    out["map_problems"] = json.loads(problems.read_text()) if problems.exists() else ["not checked yet: no session has brought a world"]
    out["last_error"] = {n: e for n in ("supervisor", "relay", "worker") if (e := _last_error(local / "logs" / f"{n}.log"))}
    return {**out, **(_run(local, session, waiting) if session else {"run": None})}
