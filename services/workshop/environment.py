"""Gateway boundary for one workshop. The factory receives its ID and ledger path."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol, Self

from services.broker.helpers import Decision
from services.broker.takeback import Report


@dataclass(frozen=True)
class CardRequest:
    version: int
    helper: str
    template: str
    origin_id: str
    asset_sha256: str


@dataclass(frozen=True)
class AccessRequest:
    request_id: str
    helper: str
    method: str
    host: str
    path: str
    binary: str
    shown_sha256: str

    def public(self) -> dict:
        return {
            "request": self.request_id,
            "helper": self.helper,
            "method": self.method,
            "host": self.host,
            "path": self.path,
            "binary": self.binary,
        }


@dataclass(frozen=True)
class CardOutcome:
    card_bytes: bytes | None = field(repr=False)
    fetched: bool
    error: str | None
    attempt: str


@dataclass(frozen=True)
class TakeBackOutcome:
    revision: int
    status: str
    events: list[dict]

    @classmethod
    def from_report(cls, report: Report) -> Self:
        return cls(report.revision, report.status, report.events)


@dataclass(frozen=True)
class RebuildOutcome:
    version: int
    replaces: int
    card_bytes: bytes | None = field(repr=False)
    reason: str | None = None


class Environment(Protocol):
    def boot(self) -> list[str]:
        """Start the gateway and helpers. Return their IDs or raise an EnvironmentError."""
        ...

    def make_card(
        self, job: CardRequest, on_request: Callable[[AccessRequest], Decision]
    ) -> CardOutcome:
        """Run one blocking job. Different helpers may run at the same time.

        Call on_request for each reviewed draft. Use a new public request ID for
        each draft and bind the decision to the shown digest. Keep review tokens
        private. Return the intake bytes and observed fetch result. The service
        owns queue and render for job.version. Do not enqueue it a second time.
        """
        ...

    def render_plain(self, template: str) -> bytes:
        """Render a picture-free template and return its PNG bytes."""
        ...

    def take_back(self, asset_id: str, origin_id: str, helpers: list[str]) -> TakeBackOutcome:
        """Run TakeBack on this ledger's asset digest and the origin's random ID.

        Cover all listed helpers and return the broker's revision, status and events.
        """
        ...

    def rebuild(self, asset_id: str, withdrawal_revision: int) -> list[RebuildOutcome]:
        """Finish or read the broker's rebuilds on the same ledger, one per replacement.

        Return bytes from ledger.send only after recording a passing release check.
        For a failure return no bytes and a public reason code. Keep diagnostics private.
        """
        ...

    def teardown(self) -> dict:
        """Stop this workshop's resources, even after partial boot. Return cleanup results."""
        ...
