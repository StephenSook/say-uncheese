"""Hash ordered JSON evidence. Keep the final hash separately to detect truncation."""

import json
from collections.abc import Iterable
from copy import deepcopy
from hashlib import sha256
from typing import NamedTuple

DOMAIN = b"say-uncheese/evidence/v1"


class Failure(NamedTuple):
    index: int
    reason: str


def _link(previous: bytes, record: dict) -> bytes:
    body = json.dumps(
        record, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")
    digest = sha256()
    for part in (previous, body):
        digest.update(len(part).to_bytes(8, "big"))
        digest.update(part)
    return digest.digest()


def build_chain(records: Iterable[dict]) -> list[dict]:
    """Use the domain as the first predecessor. Store binary digests as hex in JSON."""
    chain = []
    previous = DOMAIN
    for record in records:
        snapshot = deepcopy(record)
        digest = _link(previous, snapshot)
        chain.append({"previous": previous.hex(), "record": snapshot, "hash": digest.hex()})
        previous = digest
    return chain


def verify(chain: list[dict], stored_head: str | None = None) -> Failure | None:
    """Return the first broken index (zero based), or None for a valid chain.

    A valid prefix with the wrong head fails at its end. Without a trusted
    head, a prefix or a fully recomputed chain can pass.
    """
    if not isinstance(chain, list):
        return Failure(0, "changed")
    previous = DOMAIN
    for index, entry in enumerate(chain):
        if not isinstance(entry, dict):
            return Failure(index, "changed")
        if entry.get("previous") != previous.hex():
            return Failure(index, "order")
        try:
            previous = _link(previous, entry["record"])
        except (KeyError, ValueError, TypeError, RecursionError):
            return Failure(index, "changed")
        if entry.get("hash") != previous.hex():
            return Failure(index, "changed")
    if stored_head is not None and previous.hex() != stored_head:
        return Failure(len(chain), "order")
    return None
