"""Keep the event fields on the page in sync with the workshop."""

import re
from pathlib import Path

from services.api.events import EVENT_NAMES

FIELDS = {
    "workshop.ready": "helpers",
    "access.requested": "request helper method host path binary",
    "grant.loaded": "request helper",
    "card.queued": "card helper template picture",
    "card.fetching": "card helper",
    "card.made": "card helper",
    "card.released": "card recipient",
    "takeback.committed": "revision",
    "policy.loaded": "helper",
    "download.cut": "helper",
    "download.none_open": "helper",
    "fetch.denied": "helper",
    "regrant.refused": "helper",
    "card.rebuilt": "card replaces",
    "card.not_rebuilt": "card reason",
    "card.none_unsent": "helper",
    "receipt.ready": "",
}


def test_event_table():
    doc = Path("docs/API.md").read_text()
    rows = re.findall(r"^\| `([a-z._]+)` \| `([^|]+)` \|", doc, re.M)
    assert len(rows) == len(EVENT_NAMES)
    assert {name for name, _ in rows} == EVENT_NAMES
    for name, data in rows:
        assert re.findall(r"(\w+):", data) == FIELDS[name].split()
