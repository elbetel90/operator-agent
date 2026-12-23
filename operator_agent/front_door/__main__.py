"""python -m operator_agent.front_door: connect to the Sim Hours relay and answer it.

The relay key is read from a file only its owner can read, never from the command line:
SIMHOURS_OPERATOR_KEY_FILE, by default ~/.config/simhours/operator-relay.key
"""

from __future__ import annotations

import logging
import os
import signal
import stat
import sys
from pathlib import Path

from .capture import Capture
from .relay import FrontDoor, Refused, RelayClient
from .store import Store

LOCAL = Path(__file__).resolve().parents[2] / ".local"


def read_key(path: Path) -> str:
    if not path.is_file():
        raise SystemExit(f"no relay key at {path}: register the endpoint and save its key there")
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise SystemExit(f"others can read {path}: run chmod 600 on it")
    key = path.read_text().strip()
    if not key.startswith("swrelay."):
        raise SystemExit(f"{path} does not hold a relay key (it starts with swrelay.)")
    return key


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    key = read_key(Path(os.environ.get("SIMHOURS_OPERATOR_KEY_FILE", "~/.config/simhours/operator-relay.key")).expanduser())
    url = os.environ.get("SIMHOURS_RELAY_URL", "https://simhours.10academy.org/api/mcp/relay")
    client = RelayClient(url, key)
    door = FrontDoor(client, Store(LOCAL / "front-door.sqlite"), Capture(LOCAL / "contract-capture.jsonl"))
    for s in (signal.SIGINT, signal.SIGTERM):
        signal.signal(s, lambda *_: door.stopping.set())
    logging.info("connecting to %s", url)
    try:
        door.run()
    except Refused as e:
        logging.error("the relay refused the key (%s)", e)
        return 2
    finally:
        client.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
