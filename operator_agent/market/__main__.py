"""python -m operator_agent.market                    check the market files and say what they hold
python -m operator_agent.market rehearse --out F   play the weeks with scripted agents; costs nothing
python -m operator_agent.market run --out F        play them with real models; needs a released version and costs money
python -m operator_agent.market verify --out F     check a finished run again, from its files
python -m operator_agent.market publish --out F    copy a real run's memory/, traces/ and release record into the repository

--kills N   let the process die up to N times, instead of what sales-week.yaml says
--only ID   play only these companies"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from ..db import Database
from ..evals.cases import ROOT
from ..evals.gate import release
from ..evals.results import commit, registry_hash
from ..openrouter import SpendLimit, connect, settings
from ..postrun import check as check_run
from .crew import Crew
from .files import load_market
from .week import Week

TOKENS_OUT = 600  # a call's answer, as measured in the official eval run of 23 Dec 2026


def _describe(market: Any) -> None:
    best = Counter(c["allows"]["best"] for c in market.companies)
    hard = Counter(b["is"] for p in market.people.values() for b in p.get("behaviours", []) if "is" in b)
    print(f"{len(market.companies)} companies, {len(market.people)} people. Best end allowed: {dict(sorted(best.items()))}")
    print(f"Difficult behaviours: {dict(sorted(hard.items()))}")


def _would_cost(tiers: dict[str, dict[str, int]]) -> float:
    """What a rehearsal's calls would cost with the real models. The texts are longer in a real run, so this is a low estimate."""
    prices = settings()["tiers"]
    return sum((t["tokens_in"] * prices[name]["usd_in"] + t["calls"] * TOKENS_OUT * prices[name]["usd_out"]) / 1e6 for name, t in tiers.items())


def _tell(report: dict[str, Any]) -> bool:
    print(json.dumps({k: report[k] for k in ("goal", "ends", "against_the_market", "messages", "faults", "costs")}, indent=1))
    return _verdict(report["checks"])


def _verdict(checks: dict[str, list[str]]) -> bool:
    for name, wrong in checks.items():
        print(f"{'ok    ' if not wrong else 'WRONG '} {name}" + "".join(f"\n         {w}" for w in wrong[:10]))
    return not any(checks.values())


def publish(run: Path, root: Path = ROOT) -> str | None:
    """Returns why the run may not stand as the submitted sales week, or None once it is copied."""
    if not (run / "report.json").is_file():
        return "that run did not finish"
    version, report = (json.loads((run / n).read_text()) for n in ("version.json", "report.json"))
    if version["kind"] != "run" or not version["gate"]["released"]:
        return "only a run with real models on a released version is published"
    if wrong := [name for name, w in report["checks"].items() if w]:
        return f"checks that did not hold: {', '.join(wrong)}"
    for name in ("memory", "traces"):
        for old in [*(root / name).glob("week-*")]:  # the files of the run before
            shutil.rmtree(old) if old.is_dir() else old.unlink()
        shutil.copytree(run / name, root / name, dirs_exist_ok=True)
    shutil.copy(run / "report.json", root / "traces" / "sales-week.json")
    (root / "evals" / "release.json").write_text(json.dumps(version, indent=1) + "\n")
    return None


def main() -> int:
    parser = argparse.ArgumentParser(prog="operator_agent.market", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", nargs="?", default="check", choices=("check", "rehearse", "run", "verify", "publish"))
    parser.add_argument("--out", type=Path)
    parser.add_argument("--kills", type=int)
    parser.add_argument("--only", nargs="+", default=[])
    args = parser.parse_args()
    if args.command != "check" and not args.out:
        parser.error(f"{args.command} needs --out")
    try:
        market = load_market()
    except ValueError as e:
        print(e)
        return 1
    if args.command == "check":
        _describe(market)
        return 0
    if args.command == "publish":
        why = publish(args.out)
        print(why or "copied to memory/, traces/ and evals/release.json")
        return 1 if why else 0
    if args.command == "verify":
        if not (args.out / "world.json").is_file():
            parser.error(f"no finished run in {args.out}")
        return 0 if _verdict(check_run(Database(args.out / "operator.sqlite"), json.loads((args.out / "world.json").read_text()), args.out)) else 1
    if unknown := set(args.only) - {c["id"] for c in market.companies}:
        parser.error(f"no such company: {sorted(unknown)}")
    gate = release()
    if args.command == "run" and not gate.ok:
        print(f"This version may not run the sales week: {gate.why}")
        return 1
    more = {} if args.kills is None else {"kills": {**market.week["kills"], "most": args.kills, "chance": 0.3 if args.kills > 20 else market.week["kills"]["chance"]}}
    week = Week(args.out, market.only(*args.only) if args.only else market, Crew if args.command == "rehearse" else lambda *_: connect(), settings=more)
    (args.out / "version.json").write_text(json.dumps({"kind": args.command, "commit": commit(), "registry": registry_hash(), "gate": gate.as_dict()}, indent=1) + "\n")
    try:
        report = week.run()
    except SpendLimit as e:
        print(f"Stopped at {week.clock.iso()}: {e}. The records so far are in {args.out}.")
        return 1
    ok = _tell(report)
    if args.command == "rehearse":
        print(f"With real models these {report['model']['scripted']} calls would cost about {_would_cost(report['model']['tiers']):.2f} USD or more.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
