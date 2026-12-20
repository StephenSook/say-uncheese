"""Take-back refuses new picture requests and never ends an admitted download.

An OpenShell policy push cuts an open transfer, which can finish without the push. A sandbox
asks for its policy only every 10 s, so the origin can hold open transfers back for a few
seconds: almost nothing more leaves, and none can finish before the new policy loads.
"""

import hmac
import io
import json
import math
import os
import re
import secrets
import socket
import time
from bisect import bisect_left
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from socketserver import ThreadingMixIn
from threading import Lock
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

RELEASE = Path("/opt/say-uncheese/app/RELEASE")
_ASSET = r"[A-Za-z0-9_-]{22,100}"
# Keep previously issued IDs addressable for withdrawal and existing downloads.
_STORED = rf"(?:{_ASSET}|[A-Za-z0-9][A-Za-z0-9_.-]{{0,99}})"
_HELPER = r"[A-Za-z0-9_-]{1,64}"
# While a download is held, one byte at a time still shows whether its reader has gone.
HELD_PAUSE = 0.5
_CONNECTION = "say_uncheese.connection"
_HELP = b"Set X-Helper-Id to 1-64 ASCII letters, digits, underscores or hyphens."


def _headers(size, content_type):
    return [
        ("Cache-Control", "private, no-store"),
        ("Content-Type", content_type),
        ("Content-Length", str(size)),
    ]


def _response(start_response, status, data=b"", content_type="text/plain"):
    start_response(status, _headers(len(data), content_type))
    return [data] if data else []


def _left(connection):
    """Whether the reader closed its side. It sends nothing after its request."""
    if connection is None:
        return False
    try:
        return not connection.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT)
    except BlockingIOError:
        return False
    except OSError:
        return True


@dataclass
class _Counts:
    requests: int = 0
    bytes_sent: int = 0
    completed: int = 0
    closed_client: int = 0
    closed_server: int = 0
    closed_first: str = "none"
    # When the last broken download ended, on this computer's clock. 0 means never.
    closed_ms: int = 0


class _Helpers:
    """One asset's counters. The origin lock protects all updates."""

    SAMPLE = 1024

    def __init__(self):
        self.rows = {}
        self.other = _Counts()
        self.sample = []
        self.estimated = False

    def row(self, helper):
        if helper in self.rows or len(self.rows) < 64:
            return self.rows.setdefault(helper, _Counts())

        # Keep only the smallest distinct hashes. Storing every overflow ID
        # would let public requests grow a second unbounded table.
        value = hash(helper) + (1 << 63)
        index = bisect_left(self.sample, value)
        if index == len(self.sample) or self.sample[index] != value:
            self.sample.insert(index, value)
            if len(self.sample) > self.SAMPLE:
                self.sample.pop()
                self.estimated = True
        return self.other

    def report(self):
        rows = {
            "id:other" if name == "other" else name: asdict(row) for name, row in self.rows.items()
        }
        if self.other.requests:
            rows["other"] = asdict(self.other)
        folded = len(self.sample)
        if self.estimated:
            # The largest retained hash tells us what fraction we kept.
            estimate = round((self.SAMPLE - 1) * (1 << 64) / self.sample[-1])
            folded = min(self.other.requests, max(self.SAMPLE + 1, estimate))
        return {"helpers": rows, "folded_ids": folded, "folded_ids_estimated": self.estimated}


class _Download:
    """Keep an immutable snapshot. A withdrawal can slow this download but never end it."""

    def __init__(self, origin, asset_id, data, counts, connection=None):
        self.origin = origin
        self.connection = connection
        self.asset_id = asset_id
        self.data = data
        self.counts = counts
        self.offset = 0
        self.pause = origin.delay
        chunks = math.ceil(len(data) / origin.chunk_size)
        if origin.max_transfer_seconds and chunks > 1:
            self.pause = min(self.pause, origin.max_transfer_seconds / (chunks - 1))
        counts.requests += 1
        if not data:
            counts.completed += 1

    def _held(self):
        return time.monotonic() < self.origin.held.get(self.asset_id, 0)

    def _deliver(self, write):
        pause = self.pause if self.offset else 0.0
        if pause:
            time.sleep(pause)
        size = self.origin.chunk_size
        if self._held():
            time.sleep(max(0.0, HELD_PAUSE - pause))
            size = 1
            # The last byte completes the picture, so it waits until the hold is over.
            # Nothing is written meanwhile, so look for a reader that left. Its end must be dated
            # when it happens: a later date could look like a cut by OpenShell.
            while self.offset + 1 >= len(self.data) and self._held():
                if _left(self.connection):
                    raise ConnectionResetError
                time.sleep(HELD_PAUSE)
        chunk = self.data[self.offset : self.offset + size]
        write(chunk)
        with self.origin.lock:
            self.offset += len(chunk)
            self.counts.bytes_sent += len(chunk)
            if self.offset == len(self.data):
                self.counts.completed += 1

    def send(self, start_response):
        # wsgiref can fail on the last write. Count only writes that returned.
        try:
            write = start_response("200 OK", _headers(len(self.data), "application/octet-stream"))
            while self.offset < len(self.data):
                self._deliver(write)
        except ConnectionError:
            self.close()
            raise
        except Exception:
            self.close("server")
            raise

    def close(self, reason="client"):
        # Read the clock first. Waiting for the lock must not move the end past a policy load.
        ended = time.time_ns() // 1_000_000
        with self.origin.lock:
            if self.offset < len(self.data):
                if reason == "client":
                    self.counts.closed_client += 1
                else:
                    self.counts.closed_server += 1
                if self.counts.closed_first == "none":
                    self.counts.closed_first = reason
                self.counts.closed_ms = ended
            self.data = b""
            self.offset = 0


def _private(path, flags):
    return os.open(path, flags, 0o600)


class Origin:
    """Use one instance per origin. Counters live for the life of this process."""

    def __init__(
        self,
        root,
        *,
        max_bytes=10 * 1024 * 1024,
        chunk_size=65536,
        delay=0.0,
        max_transfer_seconds: float = 0.0,
        hold_seconds: float = 0.0,
    ):
        if not isinstance(chunk_size, int) or chunk_size <= 0:
            raise ValueError("Use a positive chunk_size in bytes.")
        if delay < 0 or not math.isfinite(delay):
            raise ValueError("Use a finite, nonnegative delay in seconds.")
        if max_transfer_seconds < 0 or not math.isfinite(max_transfer_seconds):
            raise ValueError("Use a finite, nonnegative max_transfer_seconds.")
        if hold_seconds < 0 or not math.isfinite(hold_seconds):
            raise ValueError("Use a finite, nonnegative hold_seconds.")
        self.directory = Path(root) / self.kind
        # A link swap must not change the version of a still-running process.
        try:
            self.version = RELEASE.read_bytes().strip()
        except FileNotFoundError:
            self.version = b"unknown"
        self.max_bytes = max_bytes
        self.chunk_size = chunk_size
        self.delay = delay
        self.max_transfer_seconds = max_transfer_seconds
        self.hold_seconds = hold_seconds
        self.lock = Lock()
        self.counts = defaultdict(_Helpers)
        # A restart forgets every count. A new name tells a reader not to trust a zero.
        self.run = secrets.token_hex(16)
        self.closed = {}  # Each picture's counts at the moment it stopped being served.
        self.held = {}  # Each withdrawn picture's end of the hold, on the monotonic clock.

    def _path(self, asset_id):
        # Hex keeps IDs distinct even on case-insensitive disks.
        return self.directory / asset_id.encode().hex()

    def put(self, asset_id: str, data: bytes):
        """Place a new asset. A withdrawn ID cannot be reused."""
        if not re.fullmatch(_ASSET, asset_id):
            raise ValueError(
                "Use --asset-id auto or a random asset_id of 22 to 100 chars from [A-Za-z0-9_-]."
            )
        if len(data) > self.max_bytes:
            raise ValueError("Reduce the asset to max_bytes or fewer bytes.")
        path = self._path(asset_id)
        with self.lock:
            self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            marker = path.with_suffix(".gone")
            if marker.exists() or path.exists():
                raise FileExistsError("Use a new asset_id.")
            # The pending name comes from the ID, so whoever removes the ID after a crash
            # can also remove a half-written copy.
            pending = path.with_suffix(".part")
            try:
                # io.open, not the builtin: the storage tests patch io.open to fail writes.
                with io.open(pending, "xb", opener=_private) as file:  # noqa: UP020
                    if file.write(data) != len(data):
                        raise OSError("Incomplete asset write.")
                    file.flush()
                    os.fsync(file.fileno())
                if marker.exists():
                    raise FileExistsError("Use a new asset_id.")
                os.link(pending, path)
            finally:
                pending.unlink(missing_ok=True)

    def _admin(self, environ, start_response, asset_id, action):
        token = os.environ.get(self.token_env, "")
        supplied = environ.get("HTTP_AUTHORIZATION", "")
        if not token or not hmac.compare_digest(supplied.encode(), f"Bearer {token}".encode()):
            return _response(start_response, "401 Unauthorized")
        method = "GET" if action == "counters" else "POST"
        if environ["REQUEST_METHOD"] != method:
            return _response(start_response, "405 Method Not Allowed")
        path = self._path(asset_id)
        marker = path.with_suffix(".gone")
        with self.lock:
            if not marker.exists() and not path.is_file():
                return _response(start_response, "404 Not Found")
            if action == "counters":
                report = {
                    "run": self.run,
                    "at_takeback": self.closed.get(asset_id),
                    "chunk_size": self.chunk_size,
                    "delay": self.delay,
                    "max_transfer_seconds": self.max_transfer_seconds,
                    "hold_seconds": self.hold_seconds,
                    **self.counts[asset_id].report(),
                }
                data = json.dumps(report).encode()
                return _response(start_response, "200 OK", data, "application/json")
            # The marker refuses requests. Keep the counts before it exists, so that no failure
            # can leave a closed picture without them. The lock keeps the two together.
            first = asset_id not in self.closed
            if first:
                self.closed[asset_id] = self.counts[asset_id].report()
            try:
                file = marker.open("ab")
            except OSError:
                # Still open, so a later take-back must count again.
                if first and not marker.exists():
                    del self.closed[asset_id]
                raise
            with file:
                os.fsync(file.fileno())
            if action == "takeback":
                self.held[asset_id] = time.monotonic() + self.hold_seconds
            if action == "purge":
                path.unlink(missing_ok=True)
            directory = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        return _response(start_response, "200 OK")

    def __call__(self, environ, start_response):
        method = environ["REQUEST_METHOD"]
        path = environ["PATH_INFO"]
        if method == "GET" and path == "/health":
            return _response(start_response, "200 OK", b"ok")
        if method == "GET" and path == "/version":
            return _response(start_response, "200 OK", self.version)
        admin = re.fullmatch(rf"/admin/({_STORED})/([^/]+)", path)
        if admin and admin[2] in self.actions:
            return self._admin(environ, start_response, admin[1], admin[2])
        match = re.fullmatch(rf"{self.prefix}({_STORED})", path)
        if not match:
            return _response(start_response, "404 Not Found")
        if method not in {"GET", "HEAD"}:
            return _response(start_response, "405 Method Not Allowed")
        helper = environ.get("HTTP_X_HELPER_ID", "")
        token = os.environ.get(self.token_env, "")
        if not re.fullmatch(_HELPER, helper) or hmac.compare_digest(
            helper.encode(), token.encode()
        ):
            start_response("400 Bad Request", _headers(len(_HELP), "text/plain"))
            return [] if method == "HEAD" else [_HELP]

        asset_id = match[1]
        source = self._path(asset_id)
        with self.lock:
            if source.with_suffix(".gone").exists():
                return _response(start_response, "410 Gone")
            try:
                if method == "HEAD":
                    size = source.stat().st_size
                    start_response("200 OK", _headers(size, "application/octet-stream"))
                    return []
                data = source.read_bytes()
            except FileNotFoundError:
                return _response(start_response, "404 Not Found")
            counts = self.counts[asset_id].row(helper)
            stream = _Download(self, asset_id, data, counts, environ.get(_CONNECTION))
        stream.send(start_response)
        return []

    def serve(self, host, port):
        cls = _IPv6Server if ":" in host else _ThreadedServer
        with make_server(host, port, self, cls, _QuietHandler) as server:
            print(f"listening on {host}:{server.server_port}", flush=True)
            server.serve_forever()


class _ThreadedServer(ThreadingMixIn, WSGIServer):
    pass


class _IPv6Server(_ThreadedServer):
    address_family = socket.AF_INET6


class _QuietHandler(WSGIRequestHandler):
    def get_environ(self):
        return super().get_environ() | {_CONNECTION: self.connection}

    def log_message(self, format, *args):
        # Request lines can contain credentials sent in the wrong place.
        pass


class PictureApp(Origin):
    kind = "picture"
    prefix = "/p/"
    token_env = "PICTURE_ADMIN_TOKEN"
    actions = {"counters", "takeback", "purge"}


app = PictureApp(".run")
put = app.put
serve = app.serve
