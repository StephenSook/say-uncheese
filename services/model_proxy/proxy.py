"""Inspect model requests before forwarding them and stream each reply."""

import json
import os
import re
import time
from collections.abc import Callable
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection, HTTPSConnection
from pathlib import Path
from socketserver import ThreadingMixIn
from threading import Lock
from urllib.parse import quote, urlsplit
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server
from wsgiref.util import is_hop_by_hop

_FIX = {
    "images": "Remove the images list.",
    "image_part": "Replace the image part with text.",
    "base64": "Remove long runs of encoded text.",
    "hex": "Remove long runs of hex digits.",
    "picture_digest": "Remove the picture digest.",
    "not_json": "Send a JSON body or leave it empty.",
    "too_large": "Send a smaller body.",
    "invalid_length": "Send the complete body with a valid Content-Length.",
    "auth_missing": "Set a valid upstream credential on the host.",
    "digests_unavailable": "Restore access to the picture digests.",
    "record_unavailable": "Check the record path and file permissions.",
}


def _refuse(start_response, rule):
    status = "413 Payload Too Large" if rule == "too_large" else "400 Bad Request"
    if rule in {"auth_missing", "digests_unavailable", "record_unavailable"}:
        status = "503 Service Unavailable"
    data = json.dumps({"error": "Request refused", "rule": rule, "fix": _FIX[rule]}).encode()
    start_response(
        status,
        [
            ("Content-Type", "application/json"),
            ("Cache-Control", "no-store"),
            ("Content-Length", str(len(data))),
        ],
    )
    return [data]


def _read_body(environ, stream, limit):
    # wsgiref does not decode chunked request bodies.
    size = environ.get("CONTENT_LENGTH") or "0"
    if environ.get("HTTP_TRANSFER_ENCODING") or not re.fullmatch("[0-9]+", size):
        return None, None, "invalid_length"
    try:
        length = int(size)
    except ValueError:
        return None, None, "too_large"
    if length > limit:
        return length, None, "too_large"
    try:
        body = stream.read(length) if length else b""
    except OSError:
        return length, None, "invalid_length"
    if len(body) != length:
        return length, None, "invalid_length"
    return length, body, None


def _invalid_constant(value):
    raise ValueError("Expected a JSON number.")


def _inspect(body, digests):
    if any(digest.encode() in body for digest in digests):
        return "picture_digest"
    try:
        # Tuples preserve duplicate keys and distinguish objects from JSON arrays.
        root = json.loads(body, object_pairs_hook=tuple, parse_constant=_invalid_constant)
    except (ValueError, RecursionError):
        return "not_json"
    pending = [root]
    while pending:
        item = pending.pop()
        if isinstance(item, tuple):
            for key, value in item:
                if key == "images" and isinstance(value, list) and value:
                    return "images"
                if key == "type" and value in ("image", "image_url", "input_image", "image_file"):
                    return "image_part"
                pending.extend((key, value))
        elif isinstance(item, list):
            pending.extend(item)
        elif isinstance(item, str):
            if len(item) >= 64 and any(digest in item for digest in digests):
                return "picture_digest"
            if re.search(r"[a-fA-F0-9]{256}", item):
                return "hex"
            if re.search(r"[A-Za-z0-9+/=_-]{256}", item):
                return "base64"
    return None


def _end_to_end(headers):
    omit = {"proxy-connection", "trailer"}
    for key, value in headers:
        if key.lower() == "connection":
            omit.update(name.strip().lower() for name in value.split(","))
    return [(k, v) for k, v in headers if not is_hop_by_hop(k) and k.lower() not in omit]


def _request_headers(environ):
    headers = {
        key[5:].replace("_", "-").title(): value
        for key, value in environ.items()
        if key.startswith("HTTP_") and key not in {"HTTP_HOST", "HTTP_CONTENT_LENGTH"}
    }
    if environ.get("CONTENT_TYPE"):
        headers["Content-Type"] = environ["CONTENT_TYPE"]
    return dict(_end_to_end(headers.items()))


def clean_record(record: Path, build_id: str) -> bool:
    """Require at least one pass for this build. Fail closed on unreadable lines."""
    seen = False
    try:
        with record.open(encoding="utf-8") as lines:
            for line in lines:
                row = json.loads(line)
                if not isinstance(row, dict) or "build_id" not in row:
                    return False
                if row["build_id"] == build_id:
                    if row.get("verdict") != "pass":
                        return False
                    seen = True
    except (OSError, ValueError, RecursionError):
        return False
    return seen


class ModelProxy:
    def __init__(
        self,
        upstream: str,
        *,
        record: Path,
        build_id: str,
        auth_env: str | None = None,
        max_body: int = 1_048_576,
        picture_digests: Callable[[], set[str]] = set,
        connection_factory=None,
    ):
        url = urlsplit(upstream)
        if url.scheme not in {"http", "https"} or not url.hostname or url.username is not None:
            raise ValueError("Use an HTTP or HTTPS upstream without credentials.")
        self.host = url.hostname
        self.port = url.port
        self.prefix = url.path.rstrip("/")
        default = HTTPSConnection if url.scheme == "https" else HTTPConnection
        self.connect = connection_factory or default
        self.record = record
        self.lock = Lock()
        self.build_id = build_id
        self.auth_env = auth_env
        self.max_body = max_body
        self.picture_digests = picture_digests

    def _append(self, environ, length, body, verdict):
        row = {
            "time": time.time(),
            "build_id": self.build_id,
            "method": environ["REQUEST_METHOD"],
            "path": environ["PATH_INFO"],
            "body_bytes": length,
            # A body refused before a complete read has no known digest.
            "body_sha256": sha256(body).hexdigest() if body is not None else None,
            "verdict": verdict,
        }
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW
        with self.lock:
            self.record.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd = os.open(self.record, flags, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as log:
                os.fchmod(fd, 0o600)
                log.write(json.dumps(row) + "\n")

    def __call__(self, environ, start_response):
        stream = environ.get("wsgi.input")
        environ = environ.get("model_proxy.request", environ)
        length, body, rule = _read_body(environ, stream, self.max_body)
        if body:
            try:
                digests = self.picture_digests()
            except Exception:
                rule = "digests_unavailable"
            else:
                rule = _inspect(body, digests)
        headers = _request_headers(environ)
        if not rule and self.auth_env is not None:
            value = os.environ.get(self.auth_env, "")
            if not value.strip() or not value.isascii() or not value.isprintable():
                rule = "auth_missing"
            else:
                headers["Authorization"] = f"Bearer {value}"
        try:
            self._append(environ, length, body, rule or "pass")
        except OSError:
            return _refuse(start_response, "record_unavailable")
        if rule:
            return _refuse(start_response, rule)
        path = environ.get("model_proxy.raw_path") or quote(environ["PATH_INFO"], encoding="latin1")
        if query := environ.get("QUERY_STRING"):
            path += "?" + query
        target = self.prefix + path
        return self._forward(environ["REQUEST_METHOD"], target, headers, body, start_response)

    def _forward(self, method, target, headers, body, start_response):
        with closing(self.connect(self.host, self.port, timeout=30)) as conn:
            conn.request(method, target, body=body, headers=headers)
            with closing(conn.getresponse()) as response:
                status = f"{response.status} {response.reason}"
                start_response(status, _end_to_end(response.getheaders()))
                # read() can wait for a full buffer across many small model events.
                while chunk := response.read1(65536):
                    yield chunk

    def serve(self, host, port):
        with make_server(host, port, self, _ThreadedServer, _QuietHandler) as server:
            server.serve_forever()


class _ThreadedServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


class _QuietHandler(WSGIRequestHandler):
    timeout = 30

    def get_environ(self):
        environ = super().get_environ()
        environ["model_proxy.raw_path"] = self.path.partition("?")[0]
        # Keep the request separate before wsgiref merges in the host environment.
        return environ | {"model_proxy.request": environ}

    def log_message(self, format, *args):
        # Keep the request line and its query out of the server log.
        pass
