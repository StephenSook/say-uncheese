"""Serve one workshop service and its sessions from a threaded WSGI process."""

import json
import math
import re
import time
from collections.abc import Callable, Iterable
from contextlib import ExitStack
from dataclasses import dataclass
from http import HTTPStatus
from socketserver import ThreadingMixIn
from threading import BoundedSemaphore, Lock
from urllib.parse import parse_qs, urlsplit
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from .images import MAX_BYTES, MAX_PHOTO_BYTES, photo_png, validate_png
from .routes import API_ROUTES
from .service import (
    Busy,
    OwnerWorkshops,
    PhotoRefused,
    PhotoTooLarge,
    UnknownCard,
    UnknownRequest,
    WorkshopService,
    WrongState,
)
from .session import NO_STORE_HEADERS, Sessions, SlotBusy, owner_authorized, owner_digest

_JSON_LIMIT = 16 * 1024
_CREATE_BURST = 10
_CREATES_PER_SECOND = 30 / 60
_HEADERS = (*NO_STORE_HEADERS, ("X-Content-Type-Options", "nosniff"))


@dataclass
class _Response:
    body: bytes | Iterable[bytes]
    media: str = "application/json"
    status: int = 200
    headers: tuple[tuple[str, str], ...] = ()


def _json(data, status=200, headers=()):
    return _Response(json.dumps(data, allow_nan=False).encode(), status=status, headers=headers)


def _error(status, error, fix, headers=()):
    return _json({"error": error, "fix": fix}, status, headers)


def _busy(error=None):
    seconds = 2
    headers = ()
    message = "The workshop is busy. Please try again."
    if isinstance(error, SlotBusy):
        headers = (("X-Workshop-Reason", error.reason),)
        seconds = error.retry_after
        duration = f"{seconds} second" + ("" if seconds == 1 else "s")
        message = {
            "idle": "The workshop is in use. If it stays idle, "
            f"you can try again in about {duration}.",
            "session": f"The workshop is in use. This session ends in at most {duration}.",
            "cleanup": f"The last workshop is closing. Check again in about {duration}.",
            "starting": f"The workshop is getting ready. Check again in about {duration}.",
            "paused": f"New workshops are paused. Check again in {duration}.",
        }[error.reason]
    return _error(503, "busy", message, (("Retry-After", str(seconds)), *headers))


class _BadRequest(Exception):
    def __init__(self, field, fix, status=400):
        self.response = _error(status, field, fix)


def _body(env, media, limit):
    length = env.get("CONTENT_LENGTH")
    if length is None or length == "":
        raise _BadRequest("Content-Length", "Send the body size in bytes.", 411)
    if not isinstance(length, str) or not length.isascii() or not length.isdecimal():
        raise _BadRequest("Content-Length", "Send the body size as a whole number.")
    length = length.lstrip("0") or "0"
    if len(length) > len(str(limit)) or int(length) > limit:
        raise _BadRequest("Content-Length", f"Send at most {limit} bytes.", 413)
    size = int(length)
    if not size:
        return b""
    if env.get("CONTENT_TYPE", "").partition(";")[0].strip().lower() != media:
        raise _BadRequest("Content-Type", f"Use {media}.", 415)
    stream = env["wsgi.input"]
    # BufferedReader.read can make many receives under the same socket timeout.
    read = getattr(stream, "read1", stream.read)
    connection = env.get("api.connection")
    previous = connection.gettimeout() if connection else None
    deadline = time.monotonic() + 20
    data = bytearray()
    try:
        while len(data) < size:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            if connection:
                connection.settimeout(remaining)
            part = read(min(65536, size - len(data)))
            if time.monotonic() >= deadline:
                raise TimeoutError
            if not part:
                raise _BadRequest("Content-Length", "Match the number of bytes sent.")
            data.extend(part)
    except TimeoutError:
        raise _BadRequest("body", "Send the whole body within 20 seconds.") from None
    except OSError:
        raise _BadRequest("Content-Length", "Match the number of bytes sent.") from None
    finally:
        if connection:
            connection.settimeout(previous)
    return bytes(data)


def _reject_large_body(env, body):
    # Send the error first. Closing with unread data can reset an active upload.
    yield body
    length = env["CONTENT_LENGTH"].lstrip("0")
    cap = 2 * MAX_PHOTO_BYTES if env.get("api.oversize") else 4 * 1024 * 1024
    left = cap if len(length) > len(str(cap)) else min(int(length), cap)
    deadline = time.monotonic() + 1
    try:
        while left and (remaining := deadline - time.monotonic()) > 0:
            env["api.connection"].settimeout(remaining)
            part = env["wsgi.input"].read1(min(65536, left))
            if not part:
                break
            left -= len(part)
    except OSError:
        pass


def _unique(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError
    return fields


def _fields(env, allowed=()):
    data = _body(env, "application/json", _JSON_LIMIT)
    if not data:
        return {}
    try:
        fields = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise _BadRequest("body", "Send one valid JSON object.") from None
    if not isinstance(fields, dict) or fields.keys() - set(allowed):
        raise _BadRequest("body", "Send only the fields for this step.")
    return fields


def _cursor(query):
    params = parse_qs(query, keep_blank_values=True)
    try:
        (raw,) = params.get("after", ["0"])
        if not raw.isascii() or not raw.isdecimal():
            raise ValueError
        after = int(raw)
    except ValueError:
        raise _BadRequest("after", "Use zero or the last event number.") from None
    try:
        (raw,) = params.get("wait", ["20"])
        wait = float(raw)
        if not math.isfinite(wait) or wait < 0:
            raise ValueError
    except ValueError:
        raise _BadRequest("wait", "Use a finite number of seconds from zero up.") from None
    return after, min(wait, 25)


class ApiApp:
    def __init__(
        self,
        service: WorkshopService,
        sessions: Sessions,
        page_origin: str,
        *,
        clock: Callable[[], float] = time.monotonic,
    ):
        # One or more exact page origins, separated by commas (the site and its mirror).
        origins = tuple(page_origin.split(","))
        for one in origins:
            origin = urlsplit(one)
            if (
                origin.scheme not in ("http", "https")
                or not origin.hostname
                or origin.username is not None
                or any(c.isspace() for c in one)
                or one != f"{origin.scheme}://{origin.netloc}"
            ):
                raise ValueError("Use page origins with scheme, host and optional port.")
        if len(set(origins)) != len(origins):
            raise ValueError("List each page origin once.")
        self.service = service
        self.sessions = sessions
        self.page_origins = origins
        self.clock = clock
        self._create_lock = Lock()
        self._credits = _CREATE_BURST
        self._refilled = clock()

    def __call__(self, environ, start_response):
        response = self._serve(environ, start_response)
        next(response)  # Send headers now, even if the first event is still pending.
        return response

    def _serve(self, environ, start_response):
        # WSGI closes this iterator on disconnect, even before the first byte.
        with ExitStack() as request:
            body = self._respond(environ, start_response, request)
            yield
            yield from body

    def _respond(self, environ, start_response, request):
        origin = environ.get("HTTP_ORIGIN")
        allowed = origin in self.page_origins
        try:
            result = self._dispatch(environ, allowed, request)
        except _BadRequest as exc:
            result = exc.response
        except UnknownCard:
            result = _error(404, "card", "Choose a released card in this workshop.")
        except UnknownRequest:
            result = _error(404, "request", "Choose a pending request in this workshop.")
        except WrongState:
            result = _error(409, "wrong_state", "Complete the previous workshop step first.")
        except Busy as exc:
            result = _busy(exc)
        except Exception:
            result = _error(500, "internal", "Try the request again.")
        headers = [*_HEADERS, ("Vary", "Origin"), *result.headers]
        if allowed:
            headers.append(("Access-Control-Allow-Origin", origin))
            if result.status == 503:
                headers.append(("Access-Control-Expose-Headers", "Retry-After"))
        if result.status != 204:
            headers.append(("Content-Type", result.media))
            if isinstance(result.body, bytes):
                headers.append(("Content-Length", str(len(result.body))))
        start_response(f"{result.status} {HTTPStatus(result.status).phrase}", headers)
        if (result.status == 413 or environ.get("api.oversize")) and "api.connection" in environ:
            return _reject_large_body(environ, result.body)
        return [result.body] if isinstance(result.body, bytes) else result.body

    def _dispatch(self, env, allowed, request):
        method = env["REQUEST_METHOD"]
        for route in API_ROUTES:
            match = route.match(env["PATH_INFO"])
            if not match:
                continue
            if route.need in ("owner_token", "owner"):
                digest = owner_digest()
                if digest is None or not isinstance(self.service, OwnerWorkshops):
                    break
                if route.need == "owner" and not self.service.is_owner(match["id"]):
                    break
                if route.need == "owner_token" and method == "POST":
                    if not owner_authorized(env.get("HTTP_AUTHORIZATION"), digest):
                        break
            if method == "OPTIONS":
                if not allowed:
                    return _error(403, "origin", "Use the workshop page.")
                return _Response(
                    b"",
                    status=204,
                    headers=(
                        ("Access-Control-Allow-Methods", route.method),
                        ("Access-Control-Allow-Headers", "Authorization, Content-Type"),
                        ("Access-Control-Max-Age", "600"),
                    ),
                )
            if method != route.method:
                return _error(405, "method", f"Use {route.method}.", (("Allow", route.method),))
            if route.need and route.need != "owner_token":
                verdict = self.sessions.check(
                    env.get("HTTP_AUTHORIZATION"), match["id"], route.need
                )
                if verdict.status != 200:
                    # Keep the photo path hidden except from this workshop's chat.
                    if route.need == "owner" and verdict.kind != "takeback":
                        break
                    challenge = (("WWW-Authenticate", "Bearer"),) if verdict.status == 401 else ()
                    return _error(
                        verdict.status,
                        verdict.reason,
                        "Use this workshop's bearer token.",
                        challenge,
                    )
                activity = getattr(self.service, "activity", None)
                if activity is not None:
                    try:
                        poll = route.handler == "_events"
                        request.enter_context(activity(match["id"], poll=poll))
                    except WrongState:
                        return _error(
                            401,
                            "Invalid session",
                            "This workshop ended. Start over.",
                            (("WWW-Authenticate", "Bearer"),),
                        )
                if route.handler == "_picture" and verdict.kind == "owner":
                    # Only a failed model check admits a drawing in an owner room.
                    try:
                        return self._picture(env, match["id"])
                    except WrongState:
                        break
            return getattr(self, route.handler)(env, *match.groups())
        return _error(404, "path", "Use a listed API path.")

    def _create_owner(self, env):
        return self._create(env, owner=True)

    def _create(self, env, *, owner=False):
        # All callers share the same budget, including requests through a proxy.
        with self._create_lock:
            now = self.clock()
            earned = (now - self._refilled) * _CREATES_PER_SECOND
            self._credits = min(_CREATE_BURST, self._credits + earned)
            self._refilled = now
            if self._credits < 1:
                raise Busy
            self._credits -= 1
        fields = _fields(env, ("sender_name",))
        name = fields.get("sender_name")
        if "sender_name" in fields and (
            not isinstance(name, str)
            or len(name) > 80
            or not name.isprintable()
            or not 1 <= len(name.strip()) <= 40
        ):
            raise _BadRequest(
                "sender_name",
                "Use up to 80 printable characters, with 1 to 40 after trimming spaces.",
            )
        workshop_id, token, remaining = self.sessions.open_with_expiry(owner=owner)
        if owner:
            self.service.create(
                workshop_id,
                name,
                remaining=remaining,
                owner=True,
                takeback_token=self.sessions.takeback_token(workshop_id),
            )
        else:
            self.service.create(workshop_id, name, remaining=remaining)
        return _json({"workshop_id": workshop_id, "token": token}, 201)

    def _photo(self, env, workshop_id):
        media = env.get("CONTENT_TYPE", "").partition(";")[0].strip().lower()
        if media not in ("image/jpeg", "image/png"):
            raise _BadRequest("Content-Type", "Use image/jpeg or image/png.")
        try:
            body = _body(env, media, MAX_PHOTO_BYTES)
        except _BadRequest as exc:
            if exc.response.status != 413:
                raise
            env["api.oversize"] = True
            raise _BadRequest("photo", "Send a photo of at most 8 MiB.") from None
        try:
            try:
                png, size = photo_png(body, media)
            except ValueError:
                raise _BadRequest(
                    "photo", "Send one complete JPEG or PNG up to 4096 pixels per side."
                ) from None
            asset = self.service.put_picture(workshop_id, png, photo_size=size)
        except PhotoRefused as exc:
            return _error(409, "owner_gate", str(exc))
        except PhotoTooLarge:
            raise _BadRequest("photo", "The new PNG is too large. Reduce the photo size.") from None
        return _json({"asset_id": asset})

    def _picture(self, env, workshop_id):
        body = _body(env, "image/png", MAX_BYTES)
        try:
            png = validate_png(body)
        except ValueError as exc:
            raise _BadRequest(str(exc), "Send a PNG drawing without extra data.") from None
        return _json({"asset_id": self.service.put_picture(workshop_id, png)})

    def _grant(self, env, workshop_id):
        _fields(env)
        return _json(self.service.grant(workshop_id))

    def _approve(self, env, workshop_id):
        request = _fields(env, ("request",)).get("request")
        if not isinstance(request, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", request):
            raise _BadRequest("request", "Use the request ID from access.requested.")
        return _json(self.service.approve(workshop_id, request))

    def _take_back(self, env, workshop_id):
        _fields(env)
        return _json(self.service.take_back(workshop_id))

    def _card(self, env, workshop_id, card_id):
        data = self.service.card(workshop_id, card_id)
        if data is None:
            raise UnknownCard
        return _Response(data, "image/png")

    def _receipt(self, env, workshop_id):
        return _json(self.service.receipt(workshop_id))

    def _events(self, env, workshop_id):
        after, wait = _cursor(env.get("QUERY_STRING", ""))
        log = self.service.events(workshop_id)
        return _Response(log.stream(after, wait, clock=self.clock), "application/x-ndjson")

    def _health(self, env):
        return _json({"ok": True})

    def _status(self, env):
        return _json(self.service.status())

    def _numbers(self, env):
        return _json(self.service.numbers())

    def serve(self, host, port):
        with make_server(host, port, self, _ThreadedServer, _QuietHandler) as server:
            server.serve_forever()


class _ThreadedServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._slots = BoundedSemaphore(64)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            result = _busy()
            headers = "".join(f"{k}: {v}\r\n" for k, v in (*_HEADERS, *result.headers))
            response = (
                f"HTTP/1.0 503 Service Unavailable\r\n{headers}"
                f"Content-Type: {result.media}\r\nContent-Length: {len(result.body)}\r\n"
                "Connection: close\r\n\r\n"
            )
            try:
                request.setblocking(False)
                request.sendall(response.encode("ascii") + result.body)
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


class _QuietHandler(WSGIRequestHandler):
    timeout = 30

    def get_environ(self):
        env = super().get_environ()
        env["api.connection"] = self.connection
        return env

    def send_error(self, code, message=None, explain=None):
        # Parse errors can precede both the WSGI call and HTTP version detection.
        self.request_version = self.protocol_version
        result = _error(code, "request", "Send a valid HTTP request.")
        self.send_response(code)
        for name, value in _HEADERS:
            self.send_header(name, value)
        self.send_header("Connection", "close")
        self.send_header("Content-Type", result.media)
        self.send_header("Content-Length", str(len(result.body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(result.body)

    def log_message(self, format, *args):
        pass
