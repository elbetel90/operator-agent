"""python -m operator_agent.live run        keep the Sim Hours connection and the worker running (they start again by themselves)
python -m operator_agent.live status     what is going on; works also when nothing runs
python -m operator_agent.live tools      the tools of the market's world, as the last session showed them
python -m operator_agent.live check      what is missing in connections/simhours.yaml
python -m operator_agent.live stop       turn the kill switch on
python -m operator_agent.live resume     turn it off again; only from here
python -m operator_agent.live put KIND FILE   put in an entry (owner, product or rule) as the owner, also one that a brief may not change
python -m operator_agent.live work       the worker alone (the supervisor starts it)"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import threading
from pathlib import Path

import yaml

from ..front_door.__main__ import relay_url
from ..front_door.store import Store
from ..front_door.tools import newest
from ..mcp import down
from ..model import ModelError
from ..openrouter import NoKey, OpenRouter, connect, settings
from . import mapping
from .runs import DOOR, LOCAL, alone, end_with_parent, halt
from .status import status
from .supervisor import Supervisor
from .worker import Worker, beside


def _until_told(stopping: threading.Event) -> None:
    for s in (signal.SIGINT, signal.SIGTERM):
        signal.signal(s, lambda *_: stopping.set())


def _log(path: Path | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=[logging.StreamHandler(), *([logging.FileHandler(path)] if path else [])])
    logging.getLogger("httpx").setLevel(logging.WARNING)


def _world_tools(local: Path) -> list[dict] | None:
    path = local / "world-tools.json"
    return json.loads(path.read_text()) if path.exists() else None


def _console(local: Path, kind: str, change: dict | None = None) -> str:
    """Only this machine can write to the console table, so what stands there comes from the owner."""
    store = Store(local / DOOR)
    with store.transaction() as db:
        session = newest(db)
        if session is None:
            return "there is no run"
        if change:
            db.execute("INSERT INTO console (session, body) VALUES (?,?)", (session["id"], json.dumps({"type": "owner_change", "change": change})))
            return "handed to the worker; `status` or the traces show whether the entry was accepted"
        if kind == "stop":
            n = db.execute("SELECT COUNT(*) FROM stops").fetchone()[0]
            db.execute("UPDATE sessions SET stopped = 1 WHERE id = ?", (session["id"],))
            db.execute("INSERT INTO stops (session, id, reason, at) VALUES (?,?,'from the console',?)", (session["id"], f"console-{n + 1}", json.loads(session["body"]).get("virtual_now")))
        else:
            db.execute("UPDATE sessions SET stopped = 0 WHERE id = ?", (session["id"],))
            db.execute("INSERT INTO console (session, body) VALUES (?,?)", (session["id"], json.dumps({"type": "resume"})))
    if kind == "stop":
        halt(store, local)
        return "stopped: nothing is sent and no agent runs until `resume`"
    return "the worker starts again within a few seconds, with everything that came in meanwhile"


def short_of(model: OpenRouter, needs: float) -> str | None:
    """Why the agents would run dry, asked before any event is taken."""
    left = model.spend.limit - model.spend.total()
    if left < needs:
        return f"live_limit_usd in models.yaml has {max(left, 0):.2f} USD left and a start needs {needs:.2f}"
    try:
        credit = model.credit()
    except ModelError as e:
        return f"the model provider does not accept or answer the key: {e}"
    return f"the model key has {max(credit, 0):.2f} USD left and a start needs {needs:.2f}: raise its limit at the provider" if credit is not None and credit < needs else None


def main() -> int:
    parser = argparse.ArgumentParser(prog="operator_agent.live", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", nargs="?", default="status", choices=("run", "status", "tools", "check", "stop", "resume", "put", "work"))
    parser.add_argument("entry", nargs="*", metavar="KIND FILE")
    parser.add_argument("--anyway", action="store_true", help="with `run`: start although the models have too little credit or the market does not answer")
    parser.add_argument("--local", type=Path, default=LOCAL, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.command == "run":
        if not args.anyway and (why := down(relay_url())):
            print(f"not started: the market does not answer ({why}), and a run would lose every event. `run --anyway` starts all the same.", file=sys.stderr)
            return 1
        if settings().get("live_limit_usd") and not args.anyway:
            try:
                short = short_of(connect(live=True), settings().get("live_needs_usd", 0))
            except NoKey as e:
                short = str(e)
            if short:
                print(f"not started: {short}. `run --anyway` starts all the same.", file=sys.stderr)
                return 1
        lock = alone(args.local, "supervisor")
        (args.local / "logs").mkdir(exist_ok=True)
        _log(args.local / "logs" / "supervisor.log")
        if not settings().get("live_limit_usd"):
            logging.warning("live_limit_usd in models.yaml is 0: events are taken and answered, but no agent can work")
        supervisor = Supervisor(args.local)
        _until_told(supervisor.stopping)
        supervisor.loop()
        lock.close()
    elif args.command == "work":
        lock = alone(args.local, "worker")
        _log()
        worker = Worker(args.local, lambda: connect(live=True), aside=beside())
        _until_told(worker.stopping)
        end_with_parent(worker.stopping)
        worker.loop()
        lock.close()
    elif args.command == "status":
        print(json.dumps(status(args.local), indent=1))
    elif args.command == "tools":
        tools = _world_tools(args.local)
        print("no session has brought a world yet" if tools is None else "\n".join(f"{t['name']}: {' '.join(str(t.get('description') or '').split())[:200]}\n    {json.dumps((t.get('inputSchema') or {}).get('properties', {}))}\n    needs {(t.get('inputSchema') or {}).get('required', [])}" for t in tools))
    elif args.command == "check":
        wrong = mapping.problems(mapping.load(), _world_tools(args.local))
        print("\n".join(wrong) or "the map is complete")
        return 1 if wrong else 0
    elif args.command == "put":
        if len(args.entry) != 2 or args.entry[0] not in ("owner", "product", "rule"):
            parser.error("put needs a kind (owner, product or rule) and a YAML file")
        print(_console(args.local, "put", {"kind": args.entry[0], "entry": yaml.safe_load(Path(args.entry[1]).read_text())}))
    else:
        print(_console(args.local, args.command))
    return 0


if __name__ == "__main__":
    sys.exit(main())
