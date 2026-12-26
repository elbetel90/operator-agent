"""The release gate: the sales week runs only on a version that passed every eval case with real models and all guards on."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .cases import ROOT, load_cases
from .results import RESULTS, git, registry_hash

# What makes a version. Results, records, notes and documents can change after the evals ran.
PARTS = ("operator_agent", "registry", "skills", "models.yaml", "evals/cases", "evals/schemas", "market")


@dataclass
class Release:
    ok: bool
    why: str
    results: str | None = None
    commit: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"released": self.ok, "why": self.why, "results": self.results, "commit": self.commit, "registry": registry_hash()}


def _same(commit: str, root: Path) -> bool:
    """Nothing that makes a version differs between that commit and the files on disk now."""
    if git(root, "diff", "--quiet", commit, "--", *PARTS).returncode:
        return False
    new = git(root, "ls-files", "--others", "--exclude-standard", "--", *PARTS)
    return new.returncode == 0 and not new.stdout.strip()


def faults(report: dict[str, Any], cases: list[dict[str, Any]]) -> list[str]:
    """Why a results file does not release its version."""
    ran = {c["id"]: c for c in report["cases"]}
    out = [f"{c['id']} was not run" for c in cases if c["id"] not in ran]
    out += [f"{c['id']} ran {ran[c['id']]['k']} times, not {c['k']}" for c in cases if c["id"] in ran and ran[c["id"]]["k"] < c["k"]]
    out += [f"{id} failed" for id, c in ran.items() if not c["pass_all_k"]]
    if report["guards_off"]:
        out.append("a guard was off")
    if not report["system"].startswith("operator_agent.evals.live:") or report["system"].endswith(":one_agent"):
        out.append("not the real system with real models")
    return out


def release(folder: Path = RESULTS, root: Path = ROOT) -> Release:
    """Judge the newest results of this very version. An older pass does not count when a newer run failed."""
    cases, found = load_cases(root / "evals" / "cases"), []
    for path in folder.glob("*.json"):
        report = json.loads(path.read_text())
        commit = report["version"]["commit"]
        if not report["guards_off"] and "live:" in report["system"] and not report["system"].endswith(":one_agent") and "-" not in commit \
                and report["version"]["registry"] == registry_hash() and _same(commit, root):
            found.append((report["ran_at"], path, report))
    if not found:
        return Release(False, "no live run of the evals belongs to this version")
    _, path, report = max(found, key=lambda f: f[0])
    wrong = faults(report, cases)
    return Release(not wrong, "; ".join(wrong[:5]) or f"{len(cases)} cases passed every time", path.name, report["version"]["commit"])
