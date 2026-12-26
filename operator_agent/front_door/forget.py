"""Remove a person from what the front door keeps: its event store and its capture file."""

from __future__ import annotations

import fcntl
import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path


def _names(text: str, names: set[str]) -> bool:
    return any(re.search(rf"(?<![\w/-]){re.escape(n)}(?![\w/-])", text) for n in names)


def clean(folder: Path, names: set[str]) -> int:
    """`names` are the person's id and the ids of their events. Returns how many records were cleared."""
    done, capture, store = 0, folder / "contract-capture.jsonl", folder / "front-door.sqlite"
    if capture.exists():
        with capture.open("r+") as f:
            fcntl.flock(f, fcntl.LOCK_EX)  # the front door takes the same lock to add a line
            lines = f.readlines()
            kept = [x for x in lines if not _names(x, names)]
            if len(kept) != len(lines):
                f.seek(0)
                f.writelines(kept)
                f.truncate()
                f.flush()
                os.fsync(f.fileno())
            done += len(lines) - len(kept)
    if store.exists():
        with closing(sqlite3.connect(store, timeout=10, isolation_level=None)) as db:
            db.execute("PRAGMA secure_delete = ON")
            db.execute("BEGIN IMMEDIATE")
            for seq, id, body in db.execute("SELECT seq, id, body FROM events WHERE body != '{}'").fetchall():
                if id in names or _names(json.dumps(json.loads(body), ensure_ascii=False), names):
                    db.execute("UPDATE events SET body = '{}' WHERE seq = ?", (seq,))  # the id stays, so a repeat is still a repeat
                    done += 1
            db.execute("COMMIT")
    return done
