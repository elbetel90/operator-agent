"""Where each run keeps its files, and the stop that has to work without the worker."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import threading
from pathlib import Path
from typing import Any

from ..clock import VirtualClock, parse_time
from ..db import Database
from ..front_door.store import Store
from ..model import ScriptedModel
from ..runtime import Operator
from ..services import Services

LOCAL = Path(__file__).resolve().parents[2] / ".local"
DOOR = "front-door.sqlite"


def folder(local: Path, run: str) -> Path:
    """A name from outside becomes a safe folder name, and two names never share a folder."""
    return local / "runs" / f"{re.sub(r'[^A-Za-z0-9-]+', '-', run)[:40]}-{hashlib.sha256(run.encode()).hexdigest()[:8]}"


def halt(store: Store, local: Path) -> int:
    """Turn the kill switch on in every run that was told to stop. The connection does this itself, so a busy worker cannot delay it."""
    with store.transaction() as db:
        stops = [dict(r) for r in db.execute("SELECT * FROM stops").fetchall()]
    done = 0
    for s in stops:
        path = folder(local, s["session"]) / "operator.sqlite"
        if path.exists():
            database = Database(path)
            with database.read() as db:
                now = db.execute("SELECT body FROM state WHERE name = 'now'").fetchone()
            done += _operator(database, json.loads(now["body"]) if now else s["at"]).ingest(stop_event(s))
    return done


def stop_event(s: dict[str, Any]) -> dict[str, Any]:
    return {"type": "stop", "channel": "world", "key": f"stop|{s['id']}", "reason": s["reason"]}


def _operator(database: Database, now: str) -> Operator:
    nobody = Services(mail=None, orders=None)  # writing down a stop sends nothing and asks no model
    return Operator(database, ScriptedModel([]), VirtualClock(parse_time(now)), nobody)


def alone(local: Path, name: str) -> Any:
    """Hold a lock for as long as this process lives, so there is never a second one of its kind."""
    local.mkdir(parents=True, exist_ok=True)
    f = (local / f"{name}.lock").open("a")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise SystemExit(f"a {name} is running already") from None
    return f


def end_with_parent(stopping: threading.Event, every: float = 2.0) -> None:
    """When the supervisor is gone, its programs end too, so the next supervisor starts from nothing."""
    parent = os.getppid()

    def watch() -> None:
        while not stopping.wait(every):
            if os.getppid() != parent:
                stopping.set()
    threading.Thread(target=watch, daemon=True).start()
