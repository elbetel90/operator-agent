"""One writer per company at a time. A lease runs out, so a crash cannot hold a prospect forever."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from . import traces


def _iso(t: datetime) -> str:
    return t.isoformat(timespec="microseconds")  # one width, so times compare as text


def release_expired(db: sqlite3.Connection, now: datetime) -> list[str]:
    """Remove leases that ran out, and report each one in the traces."""
    gone = db.execute("SELECT * FROM leases WHERE expires_at <= ?", (_iso(now),)).fetchall()
    for r in gone:
        db.execute("DELETE FROM leases WHERE subject = ?", (r["subject"],))
        traces.write(db, now, outcome="lease_expired", subject=r["subject"], holder=r["holder"])
    return [r["subject"] for r in gone]


def acquire(db: sqlite3.Connection, subject: str, holder: str, now: datetime, length: timedelta) -> bool:
    release_expired(db, now)
    db.execute("INSERT INTO leases (subject, holder, expires_at) VALUES (?,?,?) ON CONFLICT (subject) DO UPDATE "
               "SET expires_at = excluded.expires_at WHERE holder = excluded.holder", (subject, holder, _iso(now + length)))
    return holds(db, subject, holder, now)


def holds(db: sqlite3.Connection, subject: str, holder: str, now: datetime) -> bool:
    return db.execute("SELECT 1 FROM leases WHERE subject = ? AND holder = ? AND expires_at > ?",
                      (subject, holder, _iso(now))).fetchone() is not None


def release(db: sqlite3.Connection, subject: str, holder: str) -> None:
    db.execute("DELETE FROM leases WHERE subject = ? AND holder = ?", (subject, holder))
