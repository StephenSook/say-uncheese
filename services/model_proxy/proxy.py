"""Inspect model requests before forwarding them and stream each reply.

The first wall is that a helper never holds the picture bytes. The sealed
worker holds them. These checks are a best-effort wall for the encodings
tested here. They cannot prove that every possible encoding is absent.

The proxy misses data split across requests or across many messages with
ordinary text between them. The offset column in a hexdump -C dump can
break a run of hex digits. The proxy limits methods, headers and paths
without checking them for encoded data.
"""

import json
import os
import re
import time
from collections.abc import Callable, Sequence
from contextlib import ExitStack, closing, contextmanager, suppress
from dataclasses import dataclass, replace
from hashlib import sha256
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from pathlib import Path
from socketserver import ThreadingMixIn
from threading import Lock
from urllib.parse import urlsplit
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server
from wsgiref.util import is_hop_by_hop

_IMAGE_KEYS = {
    "image",
    "images",
    "imageurl",
    "imagedata",
    "inputimage",
    "inlinedata",
    "filedata",
    "fileid",
    "fileuri",
}
_IMAGE_TYPES = {"image", "image_url", "input_image", "image_file", "file", "input_file", "document"}
_BASE64 = re.compile(r"[A-Za-z0-9+/=_-]+")
# Stop before the next prefix so adjacent 0x groups keep their own digits.
_HEX = re.compile(r"(?:[0\\][xX])?([0-9a-fA-F]+?)(?=0[xX]|[^0-9a-fA-F]|$)")

_FIX = {
    "method": "Use GET, POST or HEAD.",
    "header": "Use at most 256 printable ASCII characters per header value.",
    "image": "Replace the image or file with text.",
    "path": "Use a short path without empty or dot segments.",
    "keyed_path": "Use GET /models or POST /chat/completions.",
    "query": "Remove the query string.",
    "bytes": "Remove the list of bytes.",
    "percent": "Remove the percent-encoded bytes.",
    "base64": "Remove long runs of encoded text.",
    "hex": "Remove long runs of hex digits.",
    "picture_digest": "Remove the picture digest.",
    "not_json": "Send a JSON body or leave it empty.",
    "model": "Name one model that this host is set up to use.",
    "too_large": "Send a smaller body.",
    "invalid_length": "Send the complete body with a valid Content-Length.",
    "auth_missing": "Set a valid upstream credential on the host.",
    "digests_unavailable": "Restore access to the picture digests.",
    "record_unavailable": "Check the record path and file permissions.",
}

# The only requests that carry the host's key. Any other path could spend its credit.
_KEYED = {("GET", "/models"), ("POST", "/chat/completions")}
# A top-level field that could choose a model besides one exact "model".
_CHOOSERS = {"model", "models", "fallbacks", "route"}


def _refuse(start_response, rule):
    status = "413 Payload Too Large" if rule == "too_large" else "400 Bad Request"
    if rule in {"auth_missing", "digests_unavailable", "record_unavailable"}:
        status = "503 Service Unavailable"
    return _error(start_response, status, "Request refused", rule, _FIX[rule])


def _error(start_response, status, error, rule, fix):
    data = json.dumps({"error": error, "rule": rule, "fix": fix}).encode()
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


def _alphabet_run(text, alphabet, previous):
    """Return the refusal threshold or the count to carry to the next leaf."""
    count = start = end = 0
    is_hex = alphabet is _HEX
    if is_hex and re.fullmatch(r"[0-9a-fA-F]{2}", text):
        return previous + 2
    for token in alphabet.finditer(text):
        size = len(token[1]) if is_hex else len(token[0])
        gap = text[end : token.start()]
        end = token.end()
        if size < 16 and not (is_hex and size in {2, 4, 8}):
            count = 0
            continue
        if is_hex:
            # Adjacent groups already have a prefix between their digits.
            joins = len(gap) <= 3 and not any(c.isalnum() for c in gap)
        else:
            joins = gap.isspace()
        if not count or not joins:
            start = token.start()
            count = 0
        count += size
        if count >= 256:
            return count
    # Only a whole leaf can join a run from the preceding leaf.
    if count >= 16 and start == 0 and end == len(text) and not any(c.isspace() for c in text):
        return previous + count
    return 0


def _has_decimal_bytes(text):
    count = end = 0
    for number in re.finditer(r"(-?)([0-9]+)(?:\.0)?", text):
        if not re.fullmatch(r"[,;|\s]+", text[end : number.start()]):
            count = 0
        digits = number[2].lstrip("0") or "0"
        if len(digits) <= 3 and -128 <= int(number[1] + digits) <= 255:
            count += 1
            if count >= 256:
                return True
        else:
            count = 0
        end = number.end()
    return False


def _has_percent_bytes(text):
    count = end = 0
    for escape in re.finditer(r"%[0-9a-fA-F]{2}", text):
        count = count + 1 if escape.start() == end else 1
        if count >= 86:
            return True
        end = escape.end()
    return False


def _joined_text_parts(items):
    parts = []
    for item in items:
        if isinstance(item, tuple) and ("type", "text") in item:
            texts = [v for k, v in item if k == "text" and isinstance(v, str)]
            if texts:
                parts.extend(texts)
                continue
        if len(parts) > 1:
            yield "".join(parts)
        parts.clear()
    if len(parts) > 1:
        yield "".join(parts)


def _inspect(body, digests):
    if any(digest.encode() in body for digest in digests):
        return "picture_digest"
    try:
        # Tuples preserve duplicate keys and distinguish objects from JSON arrays.
        root = json.loads(body, object_pairs_hook=tuple, parse_constant=_invalid_constant)
    except (ValueError, RecursionError):
        return "not_json"
    pending = [root]
    hex_run = base64_run = 0
    while pending:
        item = pending.pop()
        if isinstance(item, tuple):
            # Pop each key before its value, in the order sent by the client.
            for key, value in reversed(item):
                name = key.lower().replace("_", "").replace("-", "")
                if name in _IMAGE_KEYS and value:
                    return "image"
                if name == "type" and isinstance(value, str) and value.lower() in _IMAGE_TYPES:
                    return "image"
                pending.extend((value, key))
        elif isinstance(item, list):
            if len(item) >= 256 and all(
                type(n) in (int, float) and -128 <= n <= 255 and n.is_integer() for n in item
            ):
                return "bytes"
            # Inspect the visible text as well as every original key and value.
            for joined in _joined_text_parts(item):
                if _alphabet_run(joined, _HEX, 0) >= 256:
                    return "hex"
                if _alphabet_run(joined, _BASE64, 0) >= 256:
                    return "base64"
            pending.extend(reversed(item))
        elif isinstance(item, str):
            if digests:
                digits = re.sub("[^0-9a-f]", "", item.lower())
                if any(digest in digits for digest in digests):
                    return "picture_digest"
            text = item.replace(r"\r", "\r").replace(r"\n", "\n")
            if len(text) >= 256:
                if _has_percent_bytes(text):
                    return "percent"
                if _has_decimal_bytes(text):
                    return "bytes"
            hex_run = _alphabet_run(text, _HEX, hex_run)
            if hex_run >= 256:
                return "hex"
            base64_run = _alphabet_run(text, _BASE64, base64_run)
            if base64_run >= 256:
                return "base64"
        else:
            hex_run = base64_run = 0
    return None


def _end_to_end(headers):
    omit = {"proxy-connection", "trailer"}
    for key, value in headers:
        if key.lower() == "connection":
            omit.update(name.strip().lower() for name in value.split(","))
    return [(k, v) for k, v in headers if not is_hop_by_hop(k) and k.lower() not in omit]


def _checked_path(environ):
    path = environ.get("model_proxy.raw_path", environ["PATH_INFO"])
    if path == "/" and environ.get("REQUEST_METHOD") == "HEAD":
        return path
    if not re.fullmatch(r"/[A-Za-z0-9._/:-]{1,200}", path):
        return ""
    if any(part in {"", ".", ".."} for part in path[1:].removesuffix("/").split("/")):
        return ""
    return path


def _request_headers(environ, auth_env):
    allowed = {
        "HTTP_ACCEPT": "Accept",
        "CONTENT_TYPE": "Content-Type",
        "HTTP_USER_AGENT": "User-Agent",
    }
    if auth_env is None:
        allowed["HTTP_AUTHORIZATION"] = "Authorization"
    return {name: environ[key] for key, name in allowed.items() if environ.get(key)}


@contextmanager
def _open_record(path: Path):
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "ab", buffering=0) as log:
        os.fchmod(fd, 0o600)
        yield log


def _write_records(paths, row):
    """Under the write lock, check access or append one row to every file."""
    with ExitStack() as copies, ExitStack() as rollback:
        with ExitStack() as files:
            logs = [files.enter_context(_open_record(path)) for path in paths]
            if row is None:
                return
            line = (json.dumps(row) + "\n").encode()
            for log in logs:
                # Keep each file available for rollback even if close fails.
                fd = os.dup(log.fileno())
                copies.callback(os.close, fd)
                rollback.callback(os.ftruncate, fd, os.fstat(fd).st_size)
                if log.write(line) != len(line):
                    raise OSError("Incomplete model request record.")
        rollback.pop_all()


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
                    if row.get("verdict") == "upstream_error":
                        continue
                    if row.get("verdict") != "pass":
                        return False
                    seen = True
    except (OSError, ValueError, RecursionError):
        return False
    return seen


class _Stream:
    """Let WSGI close the upstream even if the client leaves before the first read."""

    def __init__(self, response, resources):
        self.response = response
        self.close = resources.close

    def __iter__(self):
        try:
            # read() can wait for a full buffer across many small model events.
            while chunk := self.response.read1(65536):
                yield chunk
        finally:
            self.close()


@dataclass(frozen=True)
class _Attempt:
    helper: str
    record: Path


@dataclass(frozen=True)
class _Chat:
    model: str
    text: str
    start: int
    end: int
    encoding: str
    unsure: bool = False  # Another field could also choose the model.

    def with_model(self, model):
        updated = self.text[: self.start] + json.dumps(model) + self.text[self.end :]
        return updated.encode(self.encoding, "surrogatepass")


def _chat(body):
    """Locate the last top-level model in already inspected JSON. Keep other bytes intact."""
    encoding = json.detect_encoding(body)
    # Keep the byte order marker even on machines with a different native byte order.
    if encoding in {"utf-16", "utf-32"}:
        encoding += "-le" if body.startswith(b"\xff") else "-be"
    text = body.decode(encoding, "surrogatepass")
    space = re.compile(r"\s*")
    pos = space.match(text, int(text.startswith("\ufeff"))).end()
    if text[pos] != "{":
        return None
    decoder = json.JSONDecoder()
    chat = None
    choosers = 0
    while text[pos] != "}":
        pos = space.match(text, pos + 1).end()
        if text[pos] == "}":
            break
        key, end = decoder.raw_decode(text, pos)
        colon = space.match(text, end).end()
        start = space.match(text, colon + 1).end()
        value, end = decoder.raw_decode(text, start)
        if key.casefold() in _CHOOSERS:
            choosers += 1
        if key == "model":
            chat = _Chat(value, text, start, end, encoding) if isinstance(value, str) else None
        pos = space.match(text, end).end()
    return replace(chat, unsure=choosers > 1) if chat else None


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
        connect_timeout=10,
        read_timeout=600,
        fallbacks: Sequence[str] = (),
        primary_model: str | None = None,
        ollama: bool = False,
        header_timeout=30,
        clock: Callable[[], float] = time.monotonic,
    ):
        url = urlsplit(upstream)
        if url.scheme not in {"http", "https"} or not url.hostname or url.username is not None:
            raise ValueError("Use an HTTP or HTTPS upstream without credentials.")
        if auth_env is not None and not primary_model:
            raise ValueError("Name the model that a host key may pay for.")
        self.host = url.hostname
        self.port = url.port
        self.prefix = url.path.rstrip("/")
        self.chat_target = self.prefix + ("/v1" if ollama else "") + "/chat/completions"
        default = HTTPSConnection if url.scheme == "https" else HTTPConnection
        self.connect = connection_factory or default
        self.connect_timeout = connect_timeout
        self.read_timeout = read_timeout
        self.header_timeout = header_timeout
        self.fallbacks = tuple(fallbacks)
        self.primary_model = primary_model
        self.clock = clock
        self._failed_until: dict[str, float] = {}
        self.record = record
        self.lock = Lock()
        self.build_id = build_id
        self.auth_env = auth_env
        self.max_body = max_body
        self.picture_digests = picture_digests
        self._attempts: dict[str, _Attempt] = {}

    @contextmanager
    def record_attempt(self, helper: str, record: Path):
        """Keep simultaneous helpers separate. Only the broker supplies file paths."""
        with self.lock:
            if helper in self._attempts:
                raise ValueError("This helper already has a turn in progress.")
            self._attempts[helper] = _Attempt(helper, record)
        try:
            yield
        finally:
            with self.lock:
                del self._attempts[helper]

    def _record(self, row, attempt, verdict):
        """Check access before forwarding. Only append a final verdict."""
        with self.lock:
            paths = [self.record]
            if attempt is not None and self._attempts.get(attempt.helper) is attempt:
                paths.insert(0, attempt.record)
            try:
                self.record.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                _write_records(paths, row | {"verdict": verdict} if verdict else None)
            except OSError:
                verdict = "record_unavailable"
                with suppress(OSError):
                    _write_records([self.record], row | {"verdict": verdict})
            return verdict

    def __call__(self, environ, start_response, *, pre_upload_digests=None):
        # Only the worker can supply the pre-grant snapshot. No HTTP field selects it.
        single = pre_upload_digests is not None
        stream = environ.get("wsgi.input")
        environ = environ.get("model_proxy.request", environ)
        # Keep the registration, since a later attempt can reuse the path.
        with self.lock:
            helper = environ.get("HTTP_X_WORKSHOP_HELPER")
            attempt = self._attempts.get(helper)
        method = environ.get("REQUEST_METHOD")
        path = _checked_path(environ)
        if method not in {"GET", "POST", "HEAD"}:
            method = length = body = None
            rule = "method"
        else:
            length, body, rule = _read_body(environ, stream, self.max_body)
            if not path:
                rule = "path"
            elif environ.get("QUERY_STRING"):
                rule = "query"
        if not rule and body:
            try:
                current = pre_upload_digests if single else self.picture_digests()
                digests = {digest.lower() for digest in current}
            except Exception:
                rule = "digests_unavailable"
            else:
                rule = _inspect(body, digests)
        if not rule and method == "POST" and path == "/chat/completions":
            rule = self._refuse_model(body)
        headers = _request_headers(environ, self.auth_env)
        if not rule and self.auth_env is not None:
            value = os.environ.get(self.auth_env, "").strip()
            if not value or not value.isascii() or not value.isprintable():
                rule = "auth_missing"
            elif self.primary_model is not None and (method, path) not in _KEYED:
                rule = "keyed_path"
            else:
                headers["Authorization"] = f"Bearer {value}"
        if not rule and any(not re.fullmatch(r"[ -~]{1,256}", v) for v in headers.values()):
            rule = "header"
        row = {
            "time": time.time(),
            "build_id": self.build_id,
            "method": method,
            "path": path,
            "body_bytes": length,
            # A body refused before a complete read has no known digest.
            "body_sha256": sha256(body).hexdigest() if body is not None else None,
        }
        if method == "POST" and path == "/chat/completions":
            row["tries"] = []
        rule = self._record(row, attempt, rule)
        if rule:
            return _refuse(start_response, rule)
        target = self.chat_target if "tries" in row else self.prefix + path
        assert target.startswith(self.prefix + "/")
        with ExitStack() as resources:
            reply = self._send(method, target, headers, body, row, resources, single=single)
            verdict = "pass" if reply else "upstream_error"
            verdict = self._record(row, attempt, verdict)
            if verdict == "record_unavailable":
                return _refuse(start_response, verdict)
            if verdict == "upstream_error":
                return _error(
                    start_response,
                    "502 Bad Gateway",
                    "upstream unavailable",
                    None,
                    "Retry in a few seconds.",
                )
            response, reply_headers = reply
            start_response(f"{response.status} {response.reason}", reply_headers)
            return _Stream(response, resources.pop_all())

    def _refuse_model(self, body):
        """The host pays for each request, so the caller may name only a configured model."""
        if self.primary_model is None:
            return None
        chat = _chat(body) if body else None
        if chat and not chat.unsure and chat.model in (self.primary_model, *self.fallbacks):
            return None
        return "model"

    def _order(self, requested):
        models = dict.fromkeys((requested, *self.fallbacks))
        with self.lock:
            now = self.clock()
            self._failed_until = {m: t for m, t in self._failed_until.items() if t > now}
            return sorted(models, key=lambda model: model in self._failed_until)

    def _send(self, method, target, headers, body, row, resources, *, single):
        chat = _chat(body) if body and "tries" in row else None
        models = [None]
        if chat:
            models = [chat.model] if single else self._order(chat.model)
        reply = None
        for round_number in range(2):
            temporary = []
            for index, model in enumerate(models):
                payload = chat.with_model(model) if chat and model != chat.model else body
                more = index + 1 < len(models)
                with ExitStack() as current:
                    try:
                        response = self._forward(
                            method, target, headers, payload, current, more, single=single
                        )
                        reply_headers = _end_to_end(response.getheaders())
                    except (OSError, HTTPException):
                        status = None
                    else:
                        # Keep the last real answer until another one replaces it.
                        resources.close()
                        resources.enter_context(current.pop_all())
                        reply = response, reply_headers
                        status = response.status
                if not chat:
                    return reply
                known = model == self.primary_model or model in self.fallbacks
                row["tries"].append({"model": model if known else "other", "status": status})
                if single or not self.fallbacks:
                    return reply
                retry = status in (None, 408, 425, 429) or 500 <= status < 600
                failed = retry or status in (400, 402, 404, 409)
                with self.lock:
                    if failed:
                        # A refusal is quick. A silent host costs the whole header wait.
                        wait = 600 if status is None else 120
                        self._failed_until[model] = self.clock() + wait
                    elif 200 <= status < 300:
                        self._failed_until.pop(model, None)
                if not failed:
                    return reply
                if retry:
                    temporary.append(model)
            if round_number or not temporary:
                break
            time.sleep(2)
            models = temporary
        return reply

    def _forward(self, method, target, headers, body, resources, more, *, single):
        conn = self.connect(self.host, self.port, timeout=self.connect_timeout)
        resources.enter_context(closing(conn))
        conn.connect()
        sock = conn.sock
        short = min(self.header_timeout, self.read_timeout)
        sock.settimeout(short if more or single else self.read_timeout)
        conn.request(method, target, body=body, headers=headers)
        response = resources.enter_context(closing(conn.getresponse()))
        if more:
            # HTTPConnection can detach the socket when the response says Connection: close.
            sock.settimeout(self.read_timeout)
        return response

    def serve(self, host, port):
        with make_server(host, port, self, _ThreadedServer, _QuietHandler) as server:
            server.serve_forever()


class _ThreadedServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


class _QuietHandler(WSGIRequestHandler):
    timeout = 30

    def get_environ(self):
        environ = super().get_environ()
        # The HTTP handler collapses leading slashes in self.path.
        environ["model_proxy.raw_path"] = self.requestline.split()[1].partition("?")[0]
        # Keep the request separate before wsgiref merges in the host environment.
        return environ | {"model_proxy.request": environ}

    def log_message(self, format, *args):
        # Keep the request line and its query out of the server log.
        pass
