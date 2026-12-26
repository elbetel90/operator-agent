"""Keep the outside copies of our records up to date: the pipeline board and the owner's approvals queue.

Our database stays the truth. A changed record is shown whole, so showing it twice after a crash changes nothing.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

from . import control, traces
from .clock import VirtualClock
from .db import Database
from .services import ServiceError, Services


def reason(db: sqlite3.Connection, r: sqlite3.Row) -> str | None:
    """Why a prospect went to the owner, or was not contacted. The board says it with the state."""
    if r["stage"] == "handed_to_owner":
        by_code = db.execute("SELECT id, json_extract(body, '$.reason') AS reason FROM traces WHERE outcome = 'handed_to_owner' AND json_extract(body, '$.person') = ? ORDER BY id DESC LIMIT 1", (r["person"],)).fetchone()
        by_agent = db.execute("SELECT json_extract(args, '$.reason') AS reason FROM actions WHERE tool = 'handoff_owner' AND person = ? AND status NOT IN ('dropped', 'refused') ORDER BY id DESC LIMIT 1", (r["person"],)).fetchone()
        return next((x["reason"] for x in (by_agent, by_code) if x and x["reason"]), None)
    if r["stage"] == "unfit":
        note = db.execute("SELECT content FROM memory WHERE kind = 'qualification' AND subject = ? AND replaced_by IS NULL AND content != '' ORDER BY id DESC LIMIT 1", (r["company"],)).fetchone()
        return json.loads(note["content"])["reason"] if note else None
    return None


def _records(db: sqlite3.Connection) -> list[tuple[str, str, dict[str, Any]]]:
    out = [("pipeline", r["person"], {k: r[k] for k in ("person", "company", "product", "stage", "next_step", "next_at")} | {"reason": reason(db, r)})
           for r in db.execute("SELECT * FROM pipeline ORDER BY person")]
    for r in db.execute("SELECT a.*, o.text, o.agent, o.body, o.edited, o.product, o.amount, o.quotes, o.key FROM approvals a JOIN outbox o ON o.id = a.outbox ORDER BY a.id"):
        out.append(("approvals", str(r["id"]), {**{k: r[k] for k in ("id", "kind", "company", "person", "agent", "text", "why", "quoted", "status", "asked_at")},
                                                "product": r["product"], "amount": r["amount"] if r["amount"] is not None else next((q["amount"] for q in json.loads(r["quotes"])), 0),
                                                "subject": r["key"].partition("|")[2] if r["kind"] == "pilot_order" else f"approval-{r['id']}",
                                                "percent": next((t["percent"] for t in json.loads(r["terms"]) if t.get("percent")), None),
                                                "terms": json.loads(r["terms"]), "asks": None if r["text"] else json.loads(r["body"])}))
    return out


def show(database: Database, clock: VirtualClock, services: Services, guards_off: frozenset[str], failed: set[Any] | None = None) -> int:
    """Show every record that changed since it was last shown. A service that is down gets them next time.

    A record they have a problem with waits alone: a stop or a hand-off behind it must still get through.
    `failed` remembers across calls what they would not take now.
    """
    failed = set() if failed is None else failed
    with database.read() as db:
        if control.stopped(db, guards_off):
            return 0
        seen = {(r["place"], r["id"]): r["digest"] for r in db.execute("SELECT * FROM shown")}
        records = _records(db)
    done, down, held = [], set(), set()
    for place, id, body in records:
        digest, service = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest(), getattr(services, place)
        if service is None or place in down or place in failed or (place, id, digest) in failed or seen.get((place, id)) == digest:
            continue
        try:
            service.put(id, body)
            done.append((place, id, digest))
        except ServiceError as e:
            (held if e.answered else down).add(place)
            failed.add((place, id, digest) if e.answered else place)
    if done or down or held:
        with database.write() as db:
            db.executemany("INSERT INTO shown (place, id, digest) VALUES (?,?,?) ON CONFLICT (place, id) DO UPDATE SET digest = excluded.digest", done)
            if down or held:
                traces.write(db, clock.now(), outcome="not_shown", places=sorted(down | held))
    return len(done)
