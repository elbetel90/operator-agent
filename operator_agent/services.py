"""The outside world as the outbox sees it. Every service takes a key and can say whether it has seen it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


class ServiceError(Exception):
    """The call failed or timed out, so it is unknown whether it happened. Ask with `find` before sending again."""


class Service(Protocol):
    def send(self, *, key: str, to: str, kind: str, text: str, **fields: Any) -> str: ...
    def find(self, key: str) -> Any | None: ...


@dataclass
class Services:
    mail: Service
    orders: Service

    def of(self, kind: str) -> Service:
        return self.orders if kind == "pilot_order" else self.mail
