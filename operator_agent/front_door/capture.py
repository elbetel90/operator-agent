"""Write what Sim Hours sends, with every credential removed, so the contract can be read from it."""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any

_SECRET_NAME = re.compile(r"token|secret|authorization|password|credential|api_?key|relay_?key|signature|cookie", re.I)
_SECRET_VALUE = re.compile(r"(?:swrelay\.|swanpat_|whsec_|sk-|eyJ)[A-Za-z0-9_.\-+/=]+|Bearer\s+\S+", re.I)


def redact(value: Any, name: str = "") -> Any:
    """Keep the shape and the field names; drop the credentials."""
    if isinstance(value, dict):
        return {k: redact(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, name) for v in value]
    if isinstance(value, str):
        # A time such as token_expires_at is not a credential.
        if _SECRET_NAME.search(name) and not name.endswith("_at"):
            return "<redacted>"
        return _SECRET_VALUE.sub("<redacted>", value)
    return value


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
            f.write(line)
