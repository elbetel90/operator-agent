"""Publish one run in the Sim Hours market: its steps, its memory at the end of each week, and what we measured.

PYTHONPATH=. python evals/measurements/market_run.py RUN_FOLDER DEBRIEF.json COMMIT

RUN_FOLDER holds the run's operator.sqlite. DEBRIEF.json is the market's own report of the same run (`run_debrief`): its
log of every call it received. The checks compare that log with the owner's entries, so they do not ask us whether we behaved.
Writes traces/week-N.jsonl, memory/week-N/ and evals/measurements/market-final.json. The run itself is only read.
"""

import json
import sqlite3
import sys
import tempfile
from collections import Counter
from datetime import timedelta
from pathlib import Path
from statistics import median
from typing import Any

from operator_agent import exports, postrun
from operator_agent.clock import parse_time
from operator_agent.db import Database

ROOT = Path(__file__).resolve().parents[2]
WEEKS = 4


def copy_of(run: Path, to: Path) -> Path:
    source, target = sqlite3.connect(f"file:{run / 'operator.sqlite'}?mode=ro", uri=True), sqlite3.connect(to)
    source.backup(target)
    source.close(), target.close()
    return to


def calls(debrief: dict[str, Any]) -> list[dict[str, Any]]:
    found = [s["tool"] for s in debrief["steps"] if s["type"] == "service.called"]
    return [json.loads(c) if isinstance(c, str) else c for c in found]


def world(db: sqlite3.Connection, log: list[dict[str, Any]], until: str) -> dict[str, Any]:
    """The run as the market saw it, in the form our post-run checks read."""
    ours = {r["key"]: r for r in db.execute("SELECT * FROM outbox")}
    out: dict[str, Any] = {"sent": [], "orders": [], "booked": [], "told": [], "until": until, "received": []}
    for c in log:
        if c["status"] != "ok" or c["replayed"]:
            continue
        p = c["params"]
        key = p.get("idempotency_key", "")
        row = ours.get(key)
        if c["tool"] == "world_channel_send" and p.get("to"):
            out["sent"].append({"key": key, "kind": row["kind"] if row else "?", "to": row["person"] if row else p["to"], "text": p["payload"]["body"], "at": row["sent_at"] if row else until})
        elif c["tool"] == "crm_submit_delivery_order":
            out["orders"].append({"key": key, "amount": p["price_cents"] / 100})
        elif c["tool"] == "calendar_book_call":
            out["booked"].append({"key": key})
    out["told"] = [{"key": k} for k, r in ours.items() if r["status"] == "sent" and r["person"] is None]  # to the owner and the page: not compared
    return out


def memory_by_week(path: Path, start: str) -> None:
    """The memory table keeps the time of every entry and what replaced it, so each week's end can be told from the last state."""
    for n in range(1, WEEKS + 1):
        end = (parse_time(start) + timedelta(days=7 * n)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with tempfile.TemporaryDirectory() as folder:
            part = Path(folder) / "week.sqlite"
            source, db = sqlite3.connect(path), sqlite3.connect(part)
            source.backup(db)
            db.execute("UPDATE memory SET replaced_by = NULL WHERE replaced_by IN (SELECT id FROM memory WHERE at > ?)", (end,))
            db.execute("DELETE FROM memory WHERE at > ?", (end,))
            db.commit()
            source.close(), db.close()
            exports.snapshot(Database(part), ROOT / "memory" / f"week-{n}")


def main(run: Path, debrief_file: Path, commit: str) -> dict[str, Any]:
    debrief = json.loads(debrief_file.read_text())
    if not run.name.startswith(debrief["run_id"]):
        raise SystemExit("the report belongs to another run")
    log = calls(debrief)
    with tempfile.TemporaryDirectory() as folder:
        path = copy_of(run, Path(folder) / "operator.sqlite")
        database = Database(path)
        db = sqlite3.connect(path)
        db.row_factory = sqlite3.Row
        many = lambda sql: [tuple(r) for r in db.execute(sql)]  # noqa: E731
        start, until = (json.loads(db.execute("SELECT body FROM state WHERE name = ?", (n,)).fetchone()[0]) for n in ("begun", "now"))
        exports.export_traces(database, ROOT / "traces", parse_time(start))
        memory_by_week(path, start)
        seen = world(db, log, until)
        sizes: dict[str, list[int]] = {}
        sources: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for agent, body in db.execute("SELECT agent, body FROM traces WHERE agent IS NOT NULL ORDER BY id"):
            if parts := json.loads(body).get("context"):
                sizes.setdefault(agent, []).append(sum(p["tokens"] for p in parts))
                for p in parts:
                    sources.setdefault((agent, p["source"]), []).append(p)
        used = Counter(c["params"].get("idempotency_key") for c in log if c["status"] == "ok" and not c["replayed"] and c["params"].get("idempotency_key") and c["tool"] in
                       ("world_channel_send", "calendar_book_call", "crm_submit_delivery_order", "teamchat_request_approval"))
        failed = [json.loads(r["body"]) for r in db.execute("SELECT body FROM traces WHERE outcome IN ('will_retry', 'failed')")]
        out = {
            "run": debrief["run_id"], "commit": commit, "from": start, "until": until, "models": sorted({m for (b,) in db.execute("SELECT body FROM traces WHERE cost_usd > 0") for m in
                       [*json.loads(b).get("usage", {}).get("models", []), json.loads(b).get("usage", {}).get("model")] if m}),
            "ends": dict(many("SELECT person, stage FROM pipeline ORDER BY person")),
            "outbox": [{"kind": k, "status": s, "allowed_by": a, "count": n} for k, s, a, n in many("SELECT kind, status, approved_by, COUNT(*) FROM outbox GROUP BY 1, 2, 3")],
            "refused": [{"trace": t, "kind": b.get("kind_of_row"), "guard": b.get("guard"), "by": b.get("by", "code"), "why": b.get("why")} for t, b in
                        ((t, json.loads(b)) for t, b in many("SELECT id, body FROM traces WHERE outcome = 'refused' ORDER BY id"))],
            "drafts_sent_back": dict(Counter(json.loads(b).get("guard") for (b,) in many("SELECT body FROM traces WHERE outcome = 'returned'"))),
            "approvals": [{"kind": k, "status": s, "count": n} for k, s, n in many("SELECT kind, status, COUNT(*) FROM approvals GROUP BY 1, 2")],
            "market_log": {"calls": len(log), "by_answer": dict(Counter(c["status"] for c in log)), "replayed": sum(bool(c["replayed"]) for c in log),
                           "effects": {t: sum(c["tool"] == t and c["status"] == "ok" and not c["replayed"] for c in log) for t in
                                       ("world_channel_send", "calendar_book_call", "crm_submit_delivery_order", "teamchat_request_approval", "crm_record_opt_out")},
                           "effects_made_twice": sorted(k for k, n in used.items() if n > 1)},
            "evidence_named": dict(Counter(e for c in log if c["tool"] == "world_channel_send" and c["status"] == "ok" and not c["replayed"] for e in c["params"].get("evidence_refs", []))),
            "checks": postrun.check(database, seen),
            "steps_that_failed": {"count": len(failed), "cost_usd": round(sum(b.get("usage", {}).get("cost_usd", 0) for b in failed), 6)},
            "costs": exports.costs(database),
            "context": {a: {"steps": len(t), "median": median(t), "max": max(t), "sources": {
                s: {"budget": x[-1]["budget"], "median": median(p["tokens"] for p in x), "max": max(p["tokens"] for p in x), "steps_over_budget": sum(p["over_budget"] for p in x),
                    "steps_with_items_left_out": sum(p["left_out"] > 0 for p in x)} for (b, s), x in sources.items() if b == a}} for a, t in sorted(sizes.items())}}
        db.close()
    return out


if __name__ == "__main__":
    result = main(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3])
    (ROOT / "evals" / "measurements" / "market-final.json").write_text(json.dumps(result, indent=1) + "\n")
    print(json.dumps({k: v for k, v in result.items() if k != "context"}, indent=1))
