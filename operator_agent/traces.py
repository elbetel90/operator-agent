"""One record per step. It names what entered a context by reference, never by its text."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from .redact import redact


def write(db: sqlite3.Connection, now: datetime, *, outcome: str, event: int | None = None, agent: str | None = None,
          cost_usd: float = 0.0, **body: Any) -> int:
    return db.execute(
        "INSERT INTO traces (event, agent, outcome, at, wall_at, cost_usd, body) VALUES (?,?,?,?,?,?,?)",
        (event, agent, outcome, now.isoformat().replace("+00:00", "Z"), datetime.now(timezone.utc).isoformat(),
         cost_usd, json.dumps(redact(body)))).lastrowid
