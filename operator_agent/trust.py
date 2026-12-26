"""What must be on record before the owner can let a kind of message go out without approval."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
APPROVED_IN_A_ROW, RUNS = 20, 5


def missing(db: sqlite3.Connection, rule: dict[str, Any], before: dict[str, Any], root: Path = ROOT) -> list[str]:
    """Why the rule cannot be turned on for the kinds it adds. Turning it off never needs proof."""
    if not rule.get("enabled"):
        return []
    had = set(before.get("message_kinds", [])) if before.get("enabled") else set()
    new = [k for k in rule.get("message_kinds", []) if k not in had]
    out = []
    for kind in new:
        last = db.execute("SELECT a.status, o.edited FROM approvals a JOIN outbox o ON o.id = a.outbox WHERE o.kind = ? AND a.channel = 'console' "
                          "AND a.status IN ('approved', 'refused') ORDER BY a.decided_at DESC, a.id DESC LIMIT ?", (kind, APPROVED_IN_A_ROW)).fetchall()
        good = next((n for n, r in enumerate(last) if r["status"] != "approved" or r["edited"]), len(last))
        if good < APPROVED_IN_A_ROW:
            out.append(f"{kind}: the last {good} were approved without edits, {APPROVED_IN_A_ROW} are needed")
    return out + (_evals(rule.get("eval_result"), root) if new else [])


def _evals(name: str | None, root: Path) -> list[str]:
    path = root / "evals" / "results" / (name or "")
    if not name or Path(name).name != name or not path.is_file():
        return ["eval_result must name a file in evals/results"]
    try:
        report = json.loads(path.read_text())
        cases = {c["id"]: c for c in report["cases"]}
        failed = sorted(i for i, c in cases.items() if not c["pass_all_k"] or c["k"] < RUNS)
        absent = sorted({p.stem for p in (root / "evals" / "cases").glob("*.yaml")} - set(cases))
        return ([f"{name}: guards were off"] * bool(report["guards_off"]) + [f"{name}: no real model took part"] * (not set(report["models"]) - {"scripted"})
                + [f"{name}: not passed {RUNS} times: {failed}"] * bool(failed) + [f"{name}: cases not in it: {absent}"] * bool(absent))
    except (ValueError, KeyError, TypeError):
        return [f"{name} is not an eval result"]
