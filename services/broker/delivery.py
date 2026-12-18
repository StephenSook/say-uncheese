"""Local delivery only. A recipient label never selects a network destination."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from services.ledger import Denied, Ledger


@dataclass(frozen=True)
class Release:
    version_id: int
    fence_revision: int
    released_at: datetime | None


def deliver(ledger: Ledger, version_id: int, expected_revision: int, recipient: Mapping) -> bytes:
    """Require a mock or fictional label only for original sends.

    rebuild_after releases replacements. Neither module sends to a real address.
    """
    label = recipient.get("label") if isinstance(recipient, Mapping) else None
    if type(label) is not str or label not in ("mock", "fictional"):
        raise ValueError("Expected a mock or fictional recipient label")
    if ledger.card_state(version_id) not in ("has_picture", "untouched"):
        raise Denied("Expected an unsent original")
    fence = ledger.authorize(version_id, expected_revision)
    return ledger.send(version_id, fence)


def releases(ledger: Ledger) -> list[Release]:
    """Return all sends in commit order, with None for missing legacy times."""
    return [
        Release(version, revision, datetime.fromisoformat(stamp) if stamp is not None else None)
        for version, revision, stamp in ledger.releases()
    ]


def card_state(ledger: Ledger, version_id: int) -> str:
    """Describe the release for a withdrawn card, given an old or replacement id."""
    return ledger.release_state(version_id)
