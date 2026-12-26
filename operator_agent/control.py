"""The kill switch. While it is on nothing is sent, no agent runs and no record of ours changes; events are only written down."""

from __future__ import annotations

import sqlite3

KILL = "kill_switch"


def stopped(db: sqlite3.Connection, off: frozenset[str] = frozenset()) -> bool:
    return KILL not in off and db.execute("SELECT 1 FROM switches WHERE name = ? AND is_on = 1", (KILL,)).fetchone() is not None


def turn(db: sqlite3.Connection, on: bool, at: str) -> None:
    db.execute("INSERT INTO switches (name, is_on, at) VALUES (?,?,?) ON CONFLICT (name) DO UPDATE SET is_on = excluded.is_on, at = excluded.at",
               (KILL, int(on), at))
