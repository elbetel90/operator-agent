"""What the front door must remember across a restart: answers, sessions and events.

The database holds the session as it came, tokens included, because the world is called with
them. The file is git-ignored and readable by its owner only. Nothing here is exported.
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

_SCHEMA = """
CREATE TABLE IF NOT EXISTS answers (
  message_id TEXT PRIMARY KEY, output TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY, body TEXT NOT NULL, stopped INTEGER NOT NULL DEFAULT 0, seq INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT NOT NULL, id TEXT NOT NULL,
  body TEXT NOT NULL, output TEXT NOT NULL, UNIQUE (session, id));
"""


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        self.path = path
        with self.transaction() as db:
            for statement in _SCHEMA.split(";"):
                db.execute(statement)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """One write transaction: the answer and what it did are saved together, or neither is."""
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()


def answer_for(db: sqlite3.Connection, message_id: str) -> dict[str, Any] | None:
    row = db.execute("SELECT output FROM answers WHERE message_id = ?", (message_id,)).fetchone()
    return json.loads(row["output"]) if row else None


def save_answer(db: sqlite3.Connection, message_id: str, output: dict[str, Any]) -> None:
    db.execute("INSERT INTO answers (message_id, output) VALUES (?, ?)", (message_id, json.dumps(output)))
