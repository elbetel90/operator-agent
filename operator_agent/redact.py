"""Find and remove credentials. Used before anything is written to a trace, to memory or to a capture file."""

from __future__ import annotations

import re
from typing import Any

_NAME = re.compile(r"tokens?$|secret|authorization|password|credential|api_?key|relay_?key|^signature$|cookie", re.I)
_VALUE = re.compile(r"(?:swrelay\.|swanpat_|whsec_|\bsk-|\beyJ|\bghp_|\bgithub_pat_|\bAKIA)[A-Za-z0-9_.\-+/=]{6,}|Bearer\s+[A-Za-z0-9_.\-+/=]{8,}", re.I)


def scrub(text: str) -> str:
    return _VALUE.sub("<redacted>", text)


def redact(value: Any, name: str = "") -> Any:
    """Keep the shape and the field names; drop the credentials."""
    if isinstance(value, dict):
        return {k: redact(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, name) for v in value]
    if isinstance(value, str):
        return "<redacted>" if _NAME.search(name) else scrub(value)
    return value


def found(text: str) -> bool:
    return bool(_VALUE.search(text))
