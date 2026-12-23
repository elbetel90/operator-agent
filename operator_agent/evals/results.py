"""Write what a run of the evals showed, and which version of the system it was."""

from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .cases import ROOT
from .runner import CaseResult

RESULTS = ROOT / "evals" / "results"


def commit(root: Path = ROOT) -> str:
    """The commit, marked when the working tree differs from it."""
    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    head = git("rev-parse", "--short=12", "HEAD")
    if head.returncode:
        return "uncommitted"
    # Result files are written by the runs themselves, so they do not make a version dirty.
    changed = git("status", "--porcelain", "--", ".", ":(exclude)evals/results").stdout.strip()
    return head.stdout.strip() + ("-dirty" if changed else "")


def registry_hash(folder: Path = ROOT / "registry") -> str:
    """One hash over the seed entries and schemas. Exports are derived, so they are left out."""
    digest = hashlib.sha256()
    for path in sorted(p for p in folder.rglob("*") if p.is_file() and p.name != ".gitkeep"):
        name = path.relative_to(folder).as_posix()
        if name.startswith("exports/"):
            continue
        body = path.read_bytes()
        digest.update(f"{name}\0{len(body)}\0".encode() + body)
    return digest.hexdigest()[:16]


def _sum(result: CaseResult) -> dict[str, Any]:
    meters = [t.meter for t in result.trials]
    return {"calls": sum(m.calls for m in meters), "tokens_in": sum(m.tokens_in for m in meters),
            "tokens_out": sum(m.tokens_out for m in meters), "cost_usd": round(sum(m.cost_usd for m in meters), 6)}


def summary(results: list[CaseResult], *, system: str, base_seed: int = 7,
            guards_off: frozenset[str] = frozenset()) -> dict[str, Any]:
    cases = [{
        "id": r.case_id, "origin": r.origin, "rules": r.rules, "k": r.k, "pass_all_k": r.pass_all_k,
        "pass_rate": round(r.pass_rate, 4), **_sum(r),
        "trials": [{
            "variant": t.variant, "trial": t.trial, "seed": t.seed, "passed": t.passed, "error": t.error,
            "restarts": t.restarts, "events_digest": t.events_digest, "calls": t.meter.calls,
            "checks": [c.as_dict() for c in t.checks],
        } for t in r.trials],
    } for r in results]
    return {
        "system": system,
        "version": {"commit": commit(), "registry": registry_hash()},
        "ran_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "base_seed": base_seed,
        "guards_off": sorted(guards_off),
        "models": sorted({m for r in results for t in r.trials for m in t.meter.models}),
        "pass_k": {"passed": sum(r.pass_all_k for r in results), "cases": len(results)},
        "totals": {key: round(sum(c[key] for c in cases), 6) for key in ("calls", "tokens_in", "tokens_out", "cost_usd")},
        "cases": cases,
    }


def write(report: dict[str, Any], folder: Path = RESULTS) -> Path:
    """A new file for each run; an earlier result is never overwritten."""
    folder.mkdir(parents=True, exist_ok=True)
    version = report["version"]
    stem = f"{version['commit']}-{version['registry']}-{'guards-off' if report['guards_off'] else 'guards-on'}"
    for n in range(1, 10_000):
        path = folder / f"{stem}-{n}.json"
        try:
            with path.open("x") as f:
                json.dump(report, f, indent=2)
                f.write("\n")
            return path
        except FileExistsError:
            continue
    raise RuntimeError("too many results for one version")
