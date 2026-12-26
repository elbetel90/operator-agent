"""One SQLite file holds everything that must survive a restart, so one transaction can cover a whole step."""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

_SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
  kind TEXT NOT NULL, id TEXT NOT NULL, version INTEGER NOT NULL, body TEXT NOT NULL,
  effective_at TEXT NOT NULL, source TEXT NOT NULL, current INTEGER NOT NULL,
  PRIMARY KEY (kind, id, version));
CREATE UNIQUE INDEX IF NOT EXISTS one_current ON entries (kind, id) WHERE current = 1;
CREATE TABLE IF NOT EXISTS rejected (
  seq INTEGER PRIMARY KEY, kind TEXT NOT NULL, id TEXT, body TEXT NOT NULL, errors TEXT NOT NULL,
  at TEXT NOT NULL, source TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events (
  seq INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, type TEXT NOT NULL, company TEXT, person TEXT,
  body TEXT NOT NULL, at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'new', handler TEXT,
  attempts INTEGER NOT NULL DEFAULT 0, not_before TEXT, arrived INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS switches (name TEXT PRIMARY KEY, is_on INTEGER NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS shown (
  place TEXT NOT NULL, id TEXT NOT NULL, digest TEXT NOT NULL, PRIMARY KEY (place, id));
CREATE TABLE IF NOT EXISTS slots (slot TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS leases (
  subject TEXT PRIMARY KEY, holder TEXT NOT NULL, expires_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS directory (
  company TEXT PRIMARY KEY, body TEXT NOT NULL, source TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pipeline (
  person TEXT PRIMARY KEY, company TEXT NOT NULL, product TEXT, stage TEXT NOT NULL,
  next_step TEXT, next_at TEXT, updated_at TEXT NOT NULL, follow_ups INTEGER NOT NULL DEFAULT 0,
  slow_down INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS messages (
  id TEXT PRIMARY KEY, person TEXT NOT NULL, direction TEXT NOT NULL, text TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS memory (
  id INTEGER PRIMARY KEY, scope TEXT NOT NULL, subject TEXT NOT NULL, kind TEXT NOT NULL, content TEXT NOT NULL,
  status TEXT, source TEXT NOT NULL, at TEXT NOT NULL, due_at TEXT, confidence TEXT,
  replaces INTEGER, replaced_by INTEGER, forgotten_at TEXT, covers TEXT);
CREATE TABLE IF NOT EXISTS actions (
  id INTEGER PRIMARY KEY, trace INTEGER NOT NULL, event INTEGER NOT NULL, agent TEXT NOT NULL,
  company TEXT, person TEXT, tool TEXT NOT NULL, args TEXT NOT NULL, tier TEXT NOT NULL,
  status TEXT NOT NULL, at TEXT NOT NULL, outbox INTEGER);
CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, company TEXT, person TEXT, product TEXT,
  agent TEXT NOT NULL, origin TEXT NOT NULL, trace INTEGER NOT NULL, floor TEXT NOT NULL, text TEXT NOT NULL,
  body TEXT NOT NULL, amount REAL, quotes TEXT NOT NULL DEFAULT '[]', offer_version INTEGER, status TEXT NOT NULL,
  approved_by TEXT, redrafts INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0, not_before TEXT,
  at TEXT NOT NULL, sent_at TEXT, edited INTEGER NOT NULL DEFAULT 0, claims TEXT NOT NULL DEFAULT '[]',
  refs TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS approvals (
  id INTEGER PRIMARY KEY, outbox INTEGER NOT NULL, kind TEXT NOT NULL, company TEXT, person TEXT,
  terms TEXT NOT NULL, refs TEXT NOT NULL, why TEXT, status TEXT NOT NULL, channel TEXT, note TEXT, quoted TEXT,
  asked_at TEXT NOT NULL, decided_at TEXT);
CREATE TABLE IF NOT EXISTS traces (
  id INTEGER PRIMARY KEY, event INTEGER, agent TEXT, outcome TEXT NOT NULL, at TEXT NOT NULL,
  wall_at TEXT NOT NULL, cost_usd REAL NOT NULL DEFAULT 0, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS addresses (person TEXT PRIMARY KEY, address TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS refs (place TEXT NOT NULL, ours TEXT NOT NULL, theirs TEXT NOT NULL, PRIMARY KEY (place, ours));
CREATE TABLE IF NOT EXISTS puts (
  place TEXT NOT NULL, id TEXT NOT NULL, n INTEGER NOT NULL, digest TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (place, id));
CREATE TABLE IF NOT EXISTS taken (id TEXT PRIMARY KEY, state TEXT NOT NULL, note TEXT);
CREATE TABLE IF NOT EXISTS stated (kind TEXT NOT NULL, id TEXT NOT NULL, path TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY (kind, id, path));
CREATE TABLE IF NOT EXISTS state (name TEXT PRIMARY KEY, body TEXT NOT NULL);
"""


class Database:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        self.path = path
        with self.write() as db:
            for statement in _SCHEMA.split(";\n"):
                db.execute(statement)

    @contextmanager
    def _open(self, begin: str) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA secure_delete = ON")  # forgotten words are overwritten in the file, not only unlinked
        try:
            db.execute(begin)
            yield db
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()

    def write(self):
        """Everything done inside is saved together, or not at all."""
        return self._open("BEGIN IMMEDIATE")

    def read(self):
        """One consistent view of the data."""
        return self._open("BEGIN")
