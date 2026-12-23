"""Virtual time. Business logic reads this clock and never the wall clock."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

_UNITS = {"d": "days", "h": "hours", "m": "minutes", "s": "seconds"}
_DURATION = re.compile(r"(?:\d+[dhms])+")


def parse_duration(text: str) -> timedelta:
    """'3d', '1h30m' or '0m' as a timedelta."""
    if not _DURATION.fullmatch(text):
        raise ValueError(f"not a duration: {text!r}")
    return timedelta(**{_UNITS[u]: int(n) for n, u in re.findall(r"(\d+)([dhms])", text)})


def parse_time(text: str) -> datetime:
    """An ISO time as an aware UTC datetime."""
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise ValueError(f"a time needs a zone: {text!r}")
    return value.astimezone(timezone.utc)


class VirtualClock:
    def __init__(self, start: datetime):
        self.start = start
        self._now = start

    def now(self) -> datetime:
        return self._now

    def iso(self) -> str:
        return self._now.isoformat().replace("+00:00", "Z")

    def at(self, offset: str) -> datetime:
        """The time 't+<duration>' names, counted from the start."""
        if not offset.startswith("t+"):
            raise ValueError(f"an offset starts with 't+': {offset!r}")
        return self.start + parse_duration(offset[2:])

    def advance_to(self, when: datetime) -> None:
        if when < self._now:
            raise ValueError("virtual time cannot go back")
        self._now = when
