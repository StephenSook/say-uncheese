"""The picture origin's admin API, as the take-back uses it (plan task LP14 wiring).

`OriginAdmin` implements the take-back's `Picture` protocol: `takeback` closes the
origin to new requests (open responses keep running, so OpenShell, not our app, cuts an
open download), `purge` deletes the bytes, and `counters` reads what each helper fetched.

The admin token is a bearer secret. It is sent only to a loopback address over plain
HTTP (the origin listens on 127.0.0.1 behind Caddy) or to an HTTPS origin, never through
a proxy, and never after a redirect.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import math
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import urlsplit

_ASSET = re.compile(r"[A-Za-z0-9_-]{22,100}")
_LIMIT = 1024 * 1024  # bytes of admin response read at most


class OriginError(RuntimeError):
    """The origin refused or could not be reached. The message names the action."""


class OriginTimeout(OriginError, TimeoutError):
    """The budget expired. A request already sent may still have taken effect."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # urllib then raises HTTPError with the redirect status


def _build_opener() -> urllib.request.OpenerDirector:
    # An empty ProxyHandler stops urllib reading proxy settings from the environment.
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


_OPENER = _build_opener()


def _loopback(host: str | None) -> bool:
    if host == "localhost":
        return True
    try:
        return host is not None and ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _check_base(url: str) -> str:
    parts = urlsplit(url)
    _ = parts.port  # raises ValueError for a port that is not 0 to 65535
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("Use an origin URL with no user, query or fragment.")
    if parts.path not in ("", "/"):
        raise ValueError("Use the origin's base URL with no path.")
    if parts.scheme == "https" and parts.hostname:
        return url.rstrip("/")
    if parts.scheme == "http" and _loopback(parts.hostname):
        return url.rstrip("/")
    raise ValueError("Use https, or http to a loopback address, for the origin admin URL.")


def _valid_counters(data: object) -> bool:
    # JSON booleans must not pass as integer counts.
    if not isinstance(data, dict) or type(data.get("chunk_size")) is not int:
        return False
    for name in ("delay", "max_transfer_seconds"):
        value = data.get(name)
        if type(value) not in (int, float) or not 0 <= value < math.inf:
            return False
    helpers = data.get("helpers")
    if not isinstance(helpers, dict):
        return False
    for row in helpers.values():
        if not isinstance(row, dict) or row.get("closed_first") not in ("none", "client", "server"):
            return False
        for name in ("requests", "bytes_sent", "completed", "closed_client", "closed_server"):
            value = row.get(name)
            if type(value) is not int or value < 0:
                return False
    return True


@dataclass(frozen=True)
class OriginAdmin:
    base_url: str
    token: str = field(repr=False)
    timeout: float = 10.0

    def __post_init__(self) -> None:
        if not isinstance(self.token, str) or not re.fullmatch(
            r"[A-Za-z0-9._~+/=-]{16,512}", self.token
        ):
            raise ValueError("Invalid origin admin token.")
        object.__setattr__(self, "base_url", _check_base(self.base_url))

    @classmethod
    def from_env(
        cls, url_env: str = "SAY_UNCHEESE_PICTURE_ADMIN", token_env: str = "PICTURE_ADMIN_TOKEN"
    ) -> OriginAdmin:
        url, token = os.environ.get(url_env, ""), os.environ.get(token_env, "")
        if not url:
            raise ValueError(f"Set {url_env} to the origin admin URL.")
        return cls(url, token)

    def _call(self, method: str, asset_id: str, action: str, timeout: float | None) -> bytes:
        if not isinstance(asset_id, str) or not _ASSET.fullmatch(asset_id):
            raise ValueError("Use the origin's asset id (22 to 100 of A-Z, a-z, 0-9, _ and -).")
        wait = self.timeout if timeout is None else min(timeout, self.timeout)
        if wait <= 0:
            raise OriginTimeout(f"{action}: no time left")
        # Every failure becomes OriginError naming only the action and an error type or
        # status, never the token or any of the response's own text.
        try:
            request = urllib.request.Request(
                f"{self.base_url}/admin/{asset_id}/{action}",
                method=method,
                data=b"" if method == "POST" else None,
                headers={"Authorization": f"Bearer {self.token}"},
            )
            with _OPENER.open(request, timeout=wait) as got:
                if got.status != 200:
                    raise OriginError(f"{action}: HTTP {got.status}")
                body = got.read(_LIMIT + 1)
                if len(body) > _LIMIT:
                    raise OriginError(f"{action}: response too large")
                length = got.headers.get("Content-Length")
                if length is not None and len(body) != int(length):
                    raise OriginError(f"{action}: short response")
                return body
        except urllib.error.HTTPError as error:
            error.close()
            raise OriginError(f"{action}: HTTP {error.code}") from None
        except (http.client.HTTPException, ValueError) as error:
            raise OriginError(f"{action}: bad response ({type(error).__name__})") from None
        except OSError as error:
            cause = error.reason if isinstance(error, urllib.error.URLError) else error
            if isinstance(cause, TimeoutError):
                raise OriginTimeout(f"{action}: timed out") from None
            raise OriginError(f"{action}: unreachable ({type(error).__name__})") from None

    def takeback(self, asset_id: str, timeout: float | None = None) -> None:
        """Close the origin to new requests for this asset. Idempotent at the origin."""
        self._call("POST", asset_id, "takeback", timeout)

    def purge(self, asset_id: str, timeout: float | None = None) -> None:
        """Delete the asset's bytes and close it to new requests. Repeating it is harmless.

        An asset the origin never held is an error (HTTP 404)."""
        self._call("POST", asset_id, "purge", timeout)

    def counters(self, asset_id: str, timeout: float | None = None) -> dict:
        """Per-helper requests, bytes sent, completions and who closed first."""
        body = self._call("GET", asset_id, "counters", timeout)
        try:
            data = json.loads(body)
        except ValueError as error:
            raise OriginError(f"counters: bad response ({type(error).__name__})") from None
        if not _valid_counters(data):
            raise OriginError("counters: unexpected shape")
        return data
