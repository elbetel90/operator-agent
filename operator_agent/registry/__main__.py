"""python -m operator_agent.registry check                 the seeds are valid and OFFER.md and RULES.md match them
python -m operator_agent.registry render                write OFFER.md and RULES.md from the seeds
python -m operator_agent.registry import --db F --at T  load the seeds into a database (T is a virtual time)
python -m operator_agent.registry export --db F         write every version, OFFER.md and RULES.md from a database"""

from __future__ import annotations

import argparse
import tempfile
from pathlib import Path

from ..clock import parse_time
from ..db import Database
from .render import offer_md, rules_md
from .store import ROOT, SEEDS, export, import_folder

DOCUMENTS = {"OFFER.md": offer_md, "RULES.md": rules_md}


def _import(database: Database, at: str) -> bool:
    with database.write() as db:
        done = import_folder(db, SEEDS, at=at)
    for p in done:
        for error in p.errors:
            print(f"refused {p.kind} {p.id}: {error}")
    print(f"{sum(p.ok for p in done)} of {len(done)} entries accepted")
    return bool(done) and all(p.ok for p in done)


def main() -> int:
    parser = argparse.ArgumentParser(prog="operator_agent.registry", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("check", "render", "import", "export"))
    parser.add_argument("--db", type=Path)
    parser.add_argument("--at", type=parse_time)
    args = parser.parse_args()
    if args.command in ("import", "export") and not args.db or args.command == "import" and not args.at:
        parser.error("import needs --db and --at; export needs --db")
    if args.command == "export" and not args.db.is_file():
        parser.error(f"no database at {args.db}")
    if args.command == "import":
        return 0 if _import(Database(args.db), args.at.isoformat().replace("+00:00", "Z")) else 1
    with tempfile.TemporaryDirectory() as folder:
        database = Database(args.db or Path(folder) / "seeds.sqlite")
        if args.command != "export" and not _import(database, "2000-01-01T00:00:00Z"):  # the documents show no time
            return 1
        with database.read() as db:
            documents = {name: make(db) for name, make in DOCUMENTS.items()}
            if args.command == "export":
                print(f"{export(db, SEEDS / 'exports')} versions exported")
    if args.command == "check":
        old = [n for n, text in documents.items() if not (ROOT / n).is_file() or (ROOT / n).read_text() != text]
        print(f"out of date: {', '.join(old)}" if old else "OFFER.md and RULES.md match the entries")
        return 1 if old else 0
    for name, text in documents.items():
        (ROOT / name).write_text(text)
    print("wrote OFFER.md and RULES.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
