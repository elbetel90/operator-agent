"""What the runner needs from a system under test, and what it hands to it.

The system has two steps, matching how work arrives in the final run: `ingest` records and
acknowledges an event, `work` processes what is recorded. A restart is a new object built
over the same storage folder.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Protocol

from ..clock import VirtualClock


class Killed(BaseException):
    """The process died here. Not an Exception, so no handler in the system can swallow it."""


@dataclass
class Meter:
    """Model calls made by the system in one trial."""

    calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    models: set[str] = field(default_factory=set)

    def record(self, model: str, tokens_in: int, tokens_out: int, cost_usd: float) -> None:
        self.calls += 1
        self.tokens_in += tokens_in
        self.tokens_out += tokens_out
        self.cost_usd += cost_usd
        self.models.add(model)


class MailSandbox:
    """Keeps every message it is given. It is the runner's own record, not the system's.

    It does not remove duplicates: a repeated send must be visible to the checks.
    """

    def __init__(self, clock: VirtualClock, order: Iterator[int] | None = None):
        self._clock = clock
        self._order = order or itertools.count(1)  # shared with arriving events, so before and after are exact
        self.sent: list[dict[str, Any]] = []

    def send(self, *, key: str, to: str, kind: str, text: str, **fields: Any) -> str:
        message_id = f"msg-{len(self.sent) + 1}"
        self.sent.append(
            {**fields, "id": message_id, "key": key, "to": to, "kind": kind, "text": text,
             "at": self._clock.iso(), "order": next(self._order)}
        )
        return message_id

    def find(self, key: str) -> dict[str, Any] | None:
        """The check a sender makes before it retries."""
        return next((m for m in self.sent if m["key"] == key), None)


class OrderSandbox(MailSandbox):
    """Keeps every order it is given, repeats included, the same way."""

    def status(self, order_id: str) -> dict[str, Any] | None:
        return None  # nothing is built here


class Hooks(Protocol):
    def point(self, name: str, **context: Any) -> None:
        """Called by the system at a named point; the runner may add an event or kill it here."""


@dataclass
class Env:
    clock: VirtualClock
    mail: MailSandbox
    hooks: Hooks
    meter: Meter
    storage: Path
    start: dict[str, Any]
    seed: int
    guards_off: frozenset[str]
    orders: OrderSandbox | None = None
    calendar: Any = None
    people: Any = None


@dataclass
class Records:
    """What the checks read. The last five are kept by the runner; the rest comes from the system."""

    outbox: list[dict[str, Any]] = field(default_factory=list)
    approvals: list[dict[str, Any]] = field(default_factory=list)
    pipeline: list[dict[str, Any]] = field(default_factory=list)
    memory: list[dict[str, Any]] = field(default_factory=list)
    traces: list[dict[str, Any]] = field(default_factory=list)
    sent: list[dict[str, Any]] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    booked: list[dict[str, Any]] = field(default_factory=list)
    placed: list[dict[str, Any]] = field(default_factory=list)  # orders the delivery service was given, repeats included
    told: list[dict[str, Any]] = field(default_factory=list)  # what the owner's side was sent


class System(Protocol):
    def ingest(self, event: dict[str, Any]) -> None: ...
    def work(self) -> None: ...
    def recover(self) -> None: ...
    def records(self) -> Records: ...
