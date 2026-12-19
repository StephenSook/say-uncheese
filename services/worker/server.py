"""Serve one workshop call per connection from the API user."""

import json
import math
import socket
import socketserver
import struct
import sys
import time
from contextlib import suppress
from threading import BoundedSemaphore

from services.api.session import SlotBusy

from .protocol import ERRORS, MAX_CARD_BYTES, MAX_LINE, encode, frame, read_frame, read_line


def linux_uid(sock):
    credentials = struct.Struct("iII")
    data = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, credentials.size)
    return credentials.unpack(data)[1]


def _seconds(value):
    if type(value) not in (float, int) or not math.isfinite(value) or value < 0:
        raise ValueError
    return value


def _unique(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError
    return values


def _log_failure(op, exc):
    sys.stderr.write(f"{op} {type(exc).__name__}\n")


def _read_request(reader):
    request = json.loads(read_line(reader).decode("utf-8"), object_pairs_hook=_unique)
    if not isinstance(request, dict) or request.keys() != {"op", "args"}:
        raise ValueError
    op, args = request["op"], request["args"]
    # Only known operation names may reach the log.
    if op not in (
        "status",
        "numbers",
        "activity",
        "create",
        "put_picture",
        "card",
        "approve",
        "events",
        "grant",
        "take_back",
        "receipt",
    ):
        raise ValueError
    return op, args


def _dispatch(service, op, args, reader, send):
    if not isinstance(args, dict):
        raise ValueError
    if op in ("status", "numbers") and not args:
        result = service.status() if op == "status" else service.numbers()
        send(encode({"ok": result}))
        return
    wid = args.pop("workshop_id", None)
    if not isinstance(wid, str):
        raise ValueError
    elif op == "activity" and args.keys() == {"poll"} and type(args["poll"]) is bool:
        # Hold the room through body validation and response delivery. EOF also
        # releases it if the API process exits without finishing the request.
        with service.activity(wid, poll=args["poll"]):
            send(encode({"ok": True}))
            reader.read(1)
        result = None
    elif op == "create" and args.keys() == {"sender_name", "expires_in"}:
        sender = args["sender_name"]
        if sender is not None and not isinstance(sender, str):
            raise ValueError
        expires = args["expires_in"]
        remaining = None
        if expires is not None:
            deadline = time.monotonic() + _seconds(expires)

            def remaining():
                return deadline - time.monotonic()

        result = service.create(wid, sender, remaining=remaining)
    elif op == "put_picture" and not args:
        result = service.put_picture(wid, read_frame(reader))
    elif op == "card" and args.keys() == {"card_id"} and isinstance(args["card_id"], str):
        data = service.card(wid, args["card_id"])
        if data is not None:
            send(encode({"ok": True}) + frame(data, limit=MAX_CARD_BYTES))
            return
        result = None
    elif op == "approve" and args.keys() == {"request_id"} and isinstance(args["request_id"], str):
        result = service.approve(wid, args["request_id"])
    elif op == "events" and args.keys() == {"after", "wait"}:
        after, wait = args["after"], _seconds(args["wait"])
        if type(after) is not int or after < 0 or wait > 25:
            raise ValueError
        for line in service.events(wid).stream(after, wait):
            if len(line) > MAX_LINE or not line.endswith(b"\n"):
                raise ValueError
            send(line)
        return
    elif op in ("grant", "take_back", "receipt") and not args:
        result = getattr(service, op)(wid)
    else:
        raise ValueError
    send(encode({"ok": result}))


class _Handler(socketserver.BaseRequestHandler):
    def handle(self):
        sock = self.request
        op = "request"
        try:
            sock.settimeout(self.server.read_timeout)
            with sock.makefile("rb") as reader:
                op, args = _read_request(reader)
                if op == "activity":
                    # No request can extend the signed session.
                    sock.settimeout(1800)
                _dispatch(self.server.service, op, args, reader, sock.sendall)
        except Exception as exc:
            _log_failure(op, exc)
            # Even known exception messages may contain private input.
            kind = type(exc)
            if op == "request" and isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError)):
                kind = ValueError
            error = {"type": "Internal"}
            if kind is SlotBusy:
                error = {"type": "Busy", "reason": exc.reason, "retry_after": exc.retry_after}
            elif kind in ERRORS.values():
                error = {"type": kind.__name__, "message": "Workshop request failed."}
            with suppress(OSError):
                sock.sendall(encode({"error": error}))


class WorkerServer(socketserver.ThreadingUnixStreamServer):
    read_timeout = 10
    request_queue_size = 64

    def __init__(self, path, service, api_uid, *, peer_uid=linux_uid, bind_and_activate=True):
        self.service = service
        self.api_uid = api_uid
        self.peer_uid = peer_uid
        # The API serves 64 requests at once. Each can hold its room open on one
        # connection while it does its work on another.
        self.slots = BoundedSemaphore(128)
        super().__init__(path, _Handler, bind_and_activate=bind_and_activate)

    def verify_request(self, request, client_address):
        try:
            return self.peer_uid(request) == self.api_uid
        except Exception as exc:
            _log_failure("peer_uid", exc)
            return False

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        # Never let socketserver print a traceback for a failed connection.
        _log_failure("connection", sys.exception())
