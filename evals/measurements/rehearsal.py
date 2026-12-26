"""Measure a rehearsal: the size of every context source against its budget, and what the checks found.

python -m operator_agent.market rehearse --out FOLDER
python evals/measurements/rehearsal.py FOLDER > evals/measurements/rehearsal.json

The agents of a rehearsal are scripted, so these figures show what code puts into a context. They say nothing about
how a real model behaves, what it costs, or how long its own notes become.
"""

import json
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path
from statistics import median


def main(run: Path) -> dict:
    db = sqlite3.connect(run / "operator.sqlite")
    whole, sources = defaultdict(list), defaultdict(list)
    for agent, body in db.execute("SELECT agent, body FROM traces WHERE agent IS NOT NULL ORDER BY id"):
        parts = json.loads(body).get("context")
        if not parts:
            continue
        whole[agent].append(sum(p["tokens"] for p in parts))
        for p in parts:
            sources[agent, p["source"]].append(p)
    version, report = json.loads((run / "version.json").read_text()), json.loads((run / "report.json").read_text())
    return {
        "kind": version["kind"], "commit": version["commit"], "registry": version["registry"], "models": "scripted",
        "tokens": "estimated by code, instructions not included",
        "agents": {a: {"steps": len(t), "median": median(t), "max": max(t), "sources": {
            s: {"budget": x[0]["budget"], "median": median(p["tokens"] for p in x), "max": max(p["tokens"] for p in x),
                "steps_over_budget": sum(p["over_budget"] for p in x), "steps_with_items_left_out": sum(p["left_out"] > 0 for p in x)}
            for (b, s), x in sources.items() if b == a}} for a, t in whole.items()},
        "report": {k: report[k] for k in ("messages", "faults", "checks")}}


if __name__ == "__main__":
    print(json.dumps(main(Path(sys.argv[1])), indent=1))
