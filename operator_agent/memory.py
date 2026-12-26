"""Memory: chosen facts in three scopes, each with its source and time. It is not the chat history."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from .redact import scrub

SCOPES = ("prospect", "work", "business")


def add(db: sqlite3.Connection, *, scope: str, subject: str, kind: str, content: str, source: str, at: str,
        status: str | None = None, due_at: str | None = None, confidence: str | None = None,
        replaces: int | None = None, covers: list[str] | None = None) -> int:
    """Write an entry. A newer entry points to the one it replaces; nothing is edited in place."""
    if scope not in SCOPES:
        raise ValueError(f"no such scope: {scope}")
    if replaces is not None:
        old = db.execute("SELECT scope, subject, replaced_by FROM memory WHERE id = ?", (replaces,)).fetchone()
        if old is None or old["replaced_by"] is not None or (old["scope"], old["subject"]) != (scope, subject):
            raise ValueError("an entry can replace only a current entry of the same scope and subject")
    new = db.execute(
        "INSERT INTO memory (scope, subject, kind, content, status, source, at, due_at, confidence, replaces, covers) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (scope, subject, kind, scrub(content), status, source, at, due_at, confidence, replaces, json.dumps(covers) if covers else None)).lastrowid
    if replaces is not None:
        db.execute("UPDATE memory SET replaced_by = ? WHERE id = ?", (new, replaces))
    return new


def current(db: sqlite3.Connection, scope: str, kinds: tuple[str, ...], subjects: tuple[str, ...] | None = None,
            status: str | None = None) -> list[dict[str, Any]]:
    """Entries nothing has replaced, newest first."""
    query = (f"SELECT * FROM memory WHERE scope = ? AND kind IN ({','.join('?' * len(kinds))}) "
             "AND replaced_by IS NULL AND forgotten_at IS NULL")
    values: list[Any] = [scope, *kinds]
    if subjects is not None:
        query += f" AND subject IN ({','.join('?' * len(subjects))})"
        values += subjects
    if status is not None:
        query += " AND status = ?"
        values.append(status)
    return [dict(r) for r in db.execute(query + " ORDER BY id DESC", values)]
