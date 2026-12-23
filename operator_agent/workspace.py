"""The folder an agent team works in: its skills, its current plan and its memory, one file per scope."""

from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path

from .memory import SCOPES, current
from .registry.store import SKILLS


def write(db: sqlite3.Connection, folder: Path) -> None:
    """Rebuild the folder's views from the database. They are read, never edited."""
    folder.mkdir(parents=True, exist_ok=True)
    shutil.copytree(SKILLS, folder / "skills", dirs_exist_ok=True)
    plan = current(db, "work", ("plan",), ("plan",))
    lines = ["# Plan", ""]
    if plan:
        body = json.loads(plan[0]["content"])
        lines += [f"Goal: {body['goal']}", "", *(f"- [ ] {i['next']} ({i['who']}, by {i['by']})" for i in body["items"]),
                  "", f"Written {plan[0]['at']}, from {plan[0]['source']}."]
    else:
        lines.append("No plan yet.")
    (folder / "plan.md").write_text("\n".join(lines) + "\n")
    (folder / "memory").mkdir(exist_ok=True)
    for scope in SCOPES:
        rows = db.execute("SELECT * FROM memory WHERE scope = ? AND forgotten_at IS NULL ORDER BY id", (scope,))
        (folder / "memory" / f"{scope}.jsonl").write_text("".join(json.dumps(dict(r)) + "\n" for r in rows))
