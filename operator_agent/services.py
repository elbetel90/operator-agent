"""The outside world as the system sees it: seven services behind one port. Nothing else may reach outside.

A service that does something takes a key and can say whether it has seen it. A service that only
shows our records takes the whole record each time, so sending it twice changes nothing.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol


class ServiceError(Exception):
    """The call failed or timed out, so it is unknown whether it happened. Ask with `find` before sending again."""

    answered = False  # True: the service is there and had a problem with this one call


class Taken(Exception):
    """The service answered, and the answer is no: a slot is gone, an order is incomplete. Trying again cannot help."""


class Service(Protocol):
    def send(self, *, key: str, to: str, kind: str, text: str, **fields: Any) -> str: ...
    def find(self, key: str) -> Any | None: ...


class Orders(Service, Protocol):
    def status(self, order_id: str) -> dict[str, Any] | None: ...


class CalendarService(Service, Protocol):
    def free(self) -> list[str]: ...


class Shown(Protocol):
    def put(self, id: str, body: dict[str, Any]) -> None: ...


@dataclass
class Services:
    mail: Service
    orders: Service
    calendar: CalendarService | None = None  # None: not connected
    pipeline: Shown | None = None
    approvals: Shown | None = None
    people: Service | None = None  # the owner and the owner's people
    posts: Service | None = None  # a page that everybody can read

    def of(self, kind: str, channel: str | None = None) -> Service | None:
        """The service for one kind of row. An order of a product that the owner delivers is a task for the owner."""
        if kind == "pilot_order":
            return self.people if channel == "owner-task" else self.orders
        return {"call": self.calendar, "question": self.people, "report": self.people, "notice": self.people, "post": self.posts}.get(kind, self.mail)
