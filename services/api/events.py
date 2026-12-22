"""Keep one in-memory event log for the lifetime of each workshop."""

import json
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from threading import Condition

OWNER_EVENT_NAMES = frozenset(
    {
        "owner.started",
        "owner.model_check",
        "owner.photo_accepted",
        "owner.photo_refused",
        "owner.telegram",
    }
)
EVENT_NAMES = frozenset(
    {
        "workshop.ready",
        "access.requested",
        "grant.loaded",
        "card.queued",
        "card.fetching",
        "card.made",
        "card.failed",
        "card.released",
        "takeback.committed",
        "policy.loaded",
        "download.cut",
        "download.none_open",
        "download.not_cut",
        "fetch.not_denied",
        "fetch.could_not_check",
        "regrant.allowed",
        "regrant.could_not_check",
        "fetch.denied",
        "regrant.refused",
        "card.rebuilt",
        "card.not_rebuilt",
        "card.none_unsent",
        "receipt.ready",
    }
)


class EventLog:
    def __init__(self):
        self._lines: list[bytes] = []
        self._changed = Condition()

    def append(self, name: str, data: dict) -> int:
        if name not in EVENT_NAMES and name not in OWNER_EVENT_NAMES:
            raise ValueError("Unknown event name.")
        if not isinstance(data, dict):
            raise ValueError("Use an object for event data.")
        with self._changed:
            seq = len(self._lines) + 1
            event = {"seq": seq, "name": name, "time": datetime.now(UTC).isoformat(), "data": data}
            line = json.dumps(event, allow_nan=False, separators=(",", ":")).encode()
            self._lines.append(line + b"\n")
            self._changed.notify_all()
            return seq

    def stream(
        self, after: int, wait: float, *, clock: Callable[[], float] = time.monotonic
    ) -> Iterator[bytes]:
        """Send the backlog, then follow new events until a single deadline."""
        with self._changed:
            backlog = self._lines[after:]
        yield from backlog
        after += len(backlog)
        deadline = clock() + wait
        while (remaining := deadline - clock()) > 0:
            with self._changed:
                if not self._changed.wait_for(lambda n=after: len(self._lines) > n, remaining):
                    return
                line = self._lines[after]
                after += 1
            yield line
