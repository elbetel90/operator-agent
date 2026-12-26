"""Write what Sim Hours sends, with every credential removed, so the contract can be read from it."""

from __future__ import annotations

import fcntl
import json
import os
import threading
from pathlib import Path
from typing import Any

from ..redact import redact


class Capture:
    def __init__(self, path: Path | None):
        self.path, self._lock = path, threading.Lock()
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, entry: dict[str, Any]) -> None:
        if not self.path:
            return
        line = json.dumps(redact(entry)) + "\n"
        with self._lock, os.fdopen(os.open(self.path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600), "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)  # a forget request rewrites this file
            f.write(line)
