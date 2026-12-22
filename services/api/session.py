"""Sign workshop tokens and check access to private responses."""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass
from threading import Lock
from typing import Self

from .service import Busy

NO_STORE_HEADERS = (("Cache-Control", "private, no-store"),)
_DOMAIN = "say-uncheese/session/v1"
_TAG_SIZE = hashlib.sha256().digest_size
_ALLOWED_NEEDS = {
    "visitor": ("visitor", "takeback"),
    "owner": ("visitor", "owner", "takeback"),
    "takeback": ("takeback",),
}


@dataclass(frozen=True, slots=True)
class Verdict:
    status: int
    reason: str
    kind: str | None


_INVALID = Verdict(401, "Invalid session", None)


def owner_digest() -> bytes | None:
    """Read on each owner request so removing the credential disables both paths."""
    path = os.environ.get("SAY_UNCHEESE_OWNER_TOKEN_FILE")
    if not path:
        return None
    # Only the one file the operator wrote counts: never a link to another file,
    # and never a file that a second name could change.
    flags = os.O_NONBLOCK | os.O_NOFOLLOW
    try:
        with open(path, "rb", opener=lambda name, mode: os.open(name, mode | flags)) as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return None
            digest = source.read(65)
    except OSError:
        return None
    return digest if re.fullmatch(rb"[a-f0-9]{64}", digest) else None


def owner_authorized(authorization: str | None, digest: bytes) -> bool:
    if not isinstance(authorization, str) or not authorization.startswith("Bearer "):
        return False
    token = authorization[7:]
    if not token or not token.isascii() or not token.isprintable() or " " in token:
        return False
    return hmac.compare_digest(hashlib.sha256(token.encode()).hexdigest().encode(), digest)


def with_no_store(headers: list[tuple[str, str]]) -> list[tuple[str, str]]:
    kept = [pair for pair in headers if pair[0].lower() != "cache-control"]
    return [*kept, *NO_STORE_HEADERS]


def _decode(value: str, *, allow_padding: bool = False) -> bytes:
    raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    canonical = base64.urlsafe_b64encode(raw).decode("ascii")
    if value != canonical.rstrip("=") and not (allow_padding and value == canonical):
        raise ValueError("Invalid base64url")
    return raw


def _payload(fields: list[str]) -> bytes:
    return json.dumps(fields, separators=(",", ":")).encode("ascii")


class SlotBusy(Busy):
    """Only a public reason and a delay may cross the worker boundary."""

    def __init__(self, reason: str, retry_after: int):
        if reason not in ("session", "idle", "cleanup", "starting", "paused"):
            raise ValueError("Invalid workshop delay reason.")
        if type(retry_after) is not int or retry_after < 1:
            raise ValueError("Expected a positive delay.")
        super().__init__(reason, retry_after)
        self.reason = reason
        self.retry_after = retry_after


class Sessions:
    def __init__(
        self, key: bytes, ttl: float = 1800.0, clock: Callable[[], float] = time.time
    ) -> None:
        if not isinstance(key, bytes) or len(key) < 32:
            raise ValueError("Use a session key of at least 32 bytes")
        self._key = key
        self._ttl = ttl
        self._clock = clock
        self._closed: dict[str, float] = {}
        self._lock = Lock()

    @classmethod
    def from_env(cls, name: str = "SAY_UNCHEESE_SESSION_KEY") -> Self:
        try:
            key = _decode(os.environ.get(name, ""), allow_padding=True)
            return cls(key)
        except ValueError:
            raise ValueError(f"Set {name} to at least 32 bytes encoded as base64url") from None

    def _tag(self, fields: list[str]) -> bytes:
        mac = hmac.new(self._key, digestmod=hashlib.sha256)
        for field in (_DOMAIN, *fields):
            part = field.encode("utf-8")
            mac.update(len(part).to_bytes(8, "big"))
            mac.update(part)
        return mac.digest()

    def _prune(self) -> float:
        """Drop expired closures in insertion order while holding the lock."""
        now = self._clock()
        while self._closed:
            oldest = next(iter(self._closed))
            if self._closed[oldest] > now:
                break
            del self._closed[oldest]
        return now

    def _issue(self, kind: str, workshop_id: str) -> tuple[str, float]:
        with self._lock:
            now = self._prune()
            # A token issued during closure must stay invalid after pruning.
            expires = now if workshop_id in self._closed else now + self._ttl
        fields = [kind, workshop_id, str(now), str(expires)]
        raw = _payload(fields) + self._tag(fields)
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("="), expires

    def open_with_expiry(self, *, owner=False) -> tuple[str, str, Callable[[], float]]:
        """Share the signed deadline and clock with cleanup without sharing the token."""
        workshop_id = secrets.token_urlsafe(16)
        token, expires = self._issue("owner" if owner else "visitor", workshop_id)
        return workshop_id, token, lambda: expires - self._clock()

    def open_workshop(self) -> tuple[str, str]:
        workshop_id, token, _ = self.open_with_expiry()
        return workshop_id, token

    def owner_token(self, workshop_id: str) -> str:
        token, _ = self._issue("owner", workshop_id)
        return token

    def takeback_token(self, workshop_id: str) -> str:
        token, _ = self._issue("takeback", workshop_id)
        return token

    def close(self, workshop_id: str) -> None:
        with self._lock:
            now = self._prune()
            self._closed.setdefault(workshop_id, now + self._ttl)

    def check(self, authorization: str | None, workshop_id: str, need: str = "visitor") -> Verdict:
        if not isinstance(authorization, str) or not authorization.startswith("Bearer "):
            return _INVALID
        try:
            raw = _decode(authorization[7:])
            payload, tag = raw[:-_TAG_SIZE], raw[-_TAG_SIZE:]
            fields = json.loads(payload.decode("ascii"))
            if not isinstance(fields, list) or not all(isinstance(f, str) for f in fields):
                return _INVALID
            kind, bound, issued, expires = fields
            if kind not in _ALLOWED_NEEDS or payload != _payload(fields):
                return _INVALID
            if not hmac.compare_digest(tag, self._tag(fields)):
                return _INVALID
            start, end = float(issued), float(expires)
        except Exception:
            return _INVALID
        with self._lock:
            now = self._prune()
            if bound in self._closed or not start <= now < end:
                return _INVALID
        if bound != workshop_id:
            return Verdict(403, "Access denied", None)
        if need not in _ALLOWED_NEEDS[kind]:
            return Verdict(403, "Access denied", kind)
        return Verdict(200, "Allowed", kind)
