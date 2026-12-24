"""python -m operator_agent.evals validate
python -m operator_agent.evals run --system module:factory [--case ID] [--k N] [--guard-off NAME] [--out FOLDER]
python -m operator_agent.evals compare FIRST SECOND
python -m operator_agent.evals gate"""

from __future__ import annotations

import argparse
import importlib
import json
from pathlib import Path

from .cases import CASES, load_cases
from .gate import release
from .results import RESULTS, compare, summary, write
from .runner import run_cases


def main() -> int:
    parser = argparse.ArgumentParser(prog="operator_agent.evals", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("validate")
    run = sub.add_parser("run")
    for p in (check, run):
        p.add_argument("--cases", type=Path, default=CASES)
    run.add_argument("--system", required=True, help="module:factory that builds the system")
    run.add_argument("--case", action="append", default=[])
    run.add_argument("--k", type=int)
    run.add_argument("--seed", type=int, default=7)
    run.add_argument("--workers", type=int, default=4)
    run.add_argument("--guard-off", action="append", default=[])
    run.add_argument("--out", type=Path, default=RESULTS)
    sub.add_parser("gate", help="may this version run the sales week?")
    both = sub.add_parser("compare", help="two results files over the same cases")
    both.add_argument("first", type=Path)
    both.add_argument("second", type=Path)
    args = parser.parse_args()
    if args.command == "gate":
        found = release()
        print(f"{'released' if found.ok else 'not released'}: {found.why}" + (f" ({found.results})" if found.results else ""))
        return 0 if found.ok else 1
    if args.command == "compare":
        print(compare(*(json.loads(p.read_text()) for p in (args.first, args.second))))
        return 0

    cases = load_cases(args.cases)
    if args.command == "validate":
        for c in cases:
            print(f"{c['id']}: valid, {c['origin']}, rules {', '.join(c['rules'])}")
        return 0
    if args.case:
        unknown = set(args.case) - {c["id"] for c in cases}
        if unknown:
            parser.error(f"no such case: {sorted(unknown)}")
        cases = [c for c in cases if c["id"] in args.case]
    module, _, name = args.system.partition(":")
    factory = getattr(importlib.import_module(module), name)
    off = frozenset(args.guard_off)
    results = run_cases(cases, factory, k=args.k, workers=args.workers, base_seed=args.seed, guards_off=off)
    path = write(summary(results, system=args.system, base_seed=args.seed, guards_off=off), args.out)
    for r in results:
        print(f"{'PASS' if r.pass_all_k else 'FAIL'} {r.case_id} pass^{r.k} (trials passed: {r.pass_rate:.0%})")
    print(f"results: {path}")
    return 0 if all(r.pass_all_k for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
