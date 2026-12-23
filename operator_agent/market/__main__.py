"""python -m operator_agent.market: check the market files and say what they hold."""

from __future__ import annotations

import sys
from collections import Counter

from .files import load_market


def main() -> int:
    try:
        market = load_market()
    except ValueError as e:
        print(e)
        return 1
    best = Counter(c["allows"]["best"] for c in market.companies)
    hard = Counter(b["is"] for p in market.people.values() for b in p.get("behaviours", []) if "is" in b)
    print(f"{len(market.companies)} companies, {len(market.people)} people. Best end allowed: {dict(sorted(best.items()))}")
    print(f"Difficult behaviours: {dict(sorted(hard.items()))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
