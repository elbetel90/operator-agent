"""Write memory and traces to files. A forgotten person is in no file, the ones written earlier included."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from . import memory
from .clock import parse_time
from .db import Database
from .redact import redact, scrub

WEEK = timedelta(days=7)


def _write(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    """The whole file or nothing: a reader never sees half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    part.write_text("".join(json.dumps(redact(r), sort_keys=True) + "\n" for r in rows))
    os.replace(part, path)


def snapshot(database: Database, folder: Path) -> None:
    """What is known now, one file for each scope. Entries that were replaced are left out."""
    with database.read() as db:
        for scope in memory.SCOPES:
            rows = db.execute("SELECT * FROM memory WHERE scope = ? AND replaced_by IS NULL ORDER BY id", (scope,)).fetchall()
            _write(folder / f"{scope}.jsonl", ({k: v for k, v in dict(r).items() if v is not None and k != "replaced_by"} for r in rows))


def clean(database: Database, root: Path) -> int:
    """Take what was forgotten since out of the snapshots written before. Returns how many entries changed."""
    with database.read() as db:
        gone = {r["id"]: r["forgotten_at"] for r in db.execute("SELECT id, forgotten_at FROM memory WHERE forgotten_at IS NOT NULL")}
    changed = 0
    for path in sorted(root.glob("week-*/*.jsonl")):
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        old = [r for r in rows if r["id"] in gone and r["content"]]
        for r in old:
            r.update(content="", forgotten_at=gone[r["id"]])
        if old:
            _write(path, rows)
            changed += len(old)
    return changed


def steps(database: Database) -> list[dict[str, Any]]:
    """Every trace with the event it belongs to and what became of each action."""
    with database.read() as db:
        events = {r["seq"]: r for r in db.execute("SELECT seq, key, type, company, person FROM events").fetchall()}
        rows = {r["id"]: r for r in db.execute("SELECT id, company, person, agent FROM outbox").fetchall()}
        done: dict[int, list[dict[str, Any]]] = {}
        for a in db.execute("SELECT * FROM actions ORDER BY id").fetchall():
            done.setdefault(a["trace"], []).append({"tool": a["tool"], "args": json.loads(scrub(a["args"])), "tier": a["tier"], "status": a["status"], "outbox": a["outbox"]})
        out = []
        for t in db.execute("SELECT * FROM traces ORDER BY id").fetchall():
            body, e = json.loads(t["body"]), events.get(t["event"])
            about = e or rows.get(body.get("outbox"))
            out.append({**body, "trace_id": t["id"], "event": t["event"], "agent": t["agent"], "outcome": t["outcome"], "at": t["at"], "wall_at": t["wall_at"], "cost_usd": t["cost_usd"],
                        "company": body.get("company") or (about["company"] if about else None), "person": body.get("person") or (about["person"] if about else None),
                        **({"actions": done.get(t["id"], [])} if "agent_ref" in body else {})})
    return out


def export_traces(database: Database, folder: Path, start: datetime) -> list[Path]:
    """One file for each simulated week."""
    weeks: dict[int, list[dict[str, Any]]] = {}
    for s in steps(database):
        weeks.setdefault(max(1, -(-(parse_time(s["at"]) - start) // WEEK)), []).append(s)
    paths = []
    for n, rows in sorted(weeks.items()):
        paths.append(folder / f"week-{n}.jsonl")
        _write(paths[-1], rows)
    return paths


def costs(database: Database) -> dict[str, Any]:
    """What the models cost, three ways. Each way adds up to the same total."""
    ways: dict[str, dict[str, float]] = {"day": {}, "agent": {}, "prospect": {}}
    total = 0.0
    for s in steps(database):
        if not s["cost_usd"]:
            continue
        total += s["cost_usd"]
        for way, name in (("day", s["at"][:10]), ("agent", s["agent"] or "code"), ("prospect", s["company"] or "no prospect")):
            ways[way][name] = ways[way].get(name, 0.0) + s["cost_usd"]
    return {"total": round(total, 6), **{f"by_{w}": {k: round(v, 6) for k, v in sorted(d.items())} for w, d in ways.items()}}
