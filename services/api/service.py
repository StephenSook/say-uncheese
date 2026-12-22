"""The coordinator supplies the workshop operations and their public results."""

from collections.abc import Callable
from typing import Protocol, runtime_checkable

from .events import EventLog


class WrongState(Exception):
    """The workshop needs a different step first."""


class Busy(Exception):
    """The requested result is temporarily unavailable."""


class PhotoRefused(Exception):
    """Only a public gate reason may cross this boundary."""

    messages = {
        "route": "This model route is not approved for photos.",
        "record_shared": "This workshop needs its own model record.",
        "record_failed": "The model record did not pass for this build.",
        "record_missing": "This workshop's model record is missing or unreadable.",
        "no_chat": "This workshop has no checked model chat yet.",
        "model_check": "The model check did not pass.",
    }

    def __init__(self, reason: str):
        if type(reason) is not str or reason not in self.messages:
            raise ValueError("Invalid photo refusal reason.")
        self.reason = reason
        super().__init__(self.messages[reason])


class PhotoTooLarge(Exception):
    """The new PNG exceeds the picture store's limit."""


class UnknownCard(Exception):
    """The workshop has no released card with this id."""


class UnknownRequest(Exception):
    """This workshop has no pending request with that id."""


class WorkshopService(Protocol):
    """Keep all data scoped to the checked workshop id."""

    def create(
        self,
        workshop_id: str,
        sender_name: str | None,
        *,
        remaining: Callable[[], float] | None = None,
    ) -> None:
        """Keep the name verbatim for the receipt only.

        Raise Busy at capacity. Evict each workshop when its token expires.
        """
        ...

    def put_picture(self, workshop_id: str, png: bytes) -> str: ...
    def grant(self, workshop_id: str) -> dict: ...
    def approve(self, workshop_id: str, request_id: str) -> dict: ...
    def take_back(self, workshop_id: str) -> dict: ...
    def card(self, workshop_id: str, card_id: str) -> bytes | None:
        """Return only released PNG bytes."""
        ...

    def receipt(self, workshop_id: str) -> dict: ...
    def events(self, workshop_id: str) -> EventLog: ...
    def status(self) -> dict: ...
    def numbers(self) -> dict: ...


@runtime_checkable
class OwnerWorkshops(WorkshopService, Protocol):
    def is_owner(self, workshop_id: str) -> bool: ...

    def create(
        self, workshop_id, sender_name, *, remaining=None, owner=False, takeback_token=None
    ) -> None: ...

    def put_picture(self, workshop_id, png, *, photo_size=None) -> str: ...
