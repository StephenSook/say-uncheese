"""Call the gateway worker over its private Unix socket."""

import json
import socket
import time
from contextlib import contextmanager, suppress

from services.worker.protocol import ERRORS, MAX_CARD_BYTES, encode, frame, read_frame, read_line

from .service import Busy, PhotoRefused
from .session import SlotBusy


def _connect(path):
    sock = socket.socket(socket.AF_UNIX)
    try:
        sock.settimeout(5)
        sock.connect(path)
        return sock
    except BaseException:
        sock.close()
        raise


def decode_reply(line):
    if not line:
        raise Busy
    reply = json.loads(line)
    if isinstance(reply, dict) and reply.keys() == {"ok"}:
        return reply["ok"]
    if isinstance(reply, dict) and reply.keys() == {"error"}:
        error = reply["error"]
        if isinstance(error, dict):
            kind = error.get("type")
            if kind == "Busy" and "retry_after" in error:
                raise SlotBusy(error.get("reason"), error["retry_after"])
            if kind == "PhotoRefused" and error.keys() == {"type", "reason"}:
                raise PhotoRefused(error["reason"])
            if kind == "Internal":
                raise RuntimeError("Internal")
            if isinstance(kind, str) and kind in ERRORS:
                raise ERRORS[kind]("Workshop request failed.")
    raise ValueError("Unknown worker reply.")


@contextmanager
def _exchange(path, op, args, data=None):
    request = encode({"op": op, "args": args})
    if data is not None:
        request += frame(data)
    try:
        with _connect(path) as sock, sock.makefile("rb") as reader:
            sock.settimeout(900 if op == "take_back" else 120)
            sock.sendall(request)
            yield reader, sock
    except OSError:
        raise Busy from None


class _Events:
    def __init__(self, path, workshop_id):
        self.path = path
        self.workshop_id = workshop_id

    def stream(self, after, wait, *, clock=time.monotonic):
        # The worker owns the wait clock. Surface initial errors before HTTP headers.
        lines = self._lines(after, wait)
        first = next(lines, None)
        if first is None:
            return iter(())

        def stream():
            yield first
            yield from lines

        return stream()

    def _lines(self, after, wait):
        args = {"workshop_id": self.workshop_id, "after": after, "wait": wait}
        with _exchange(self.path, "events", args) as (reader, _):
            while line := read_line(reader):
                event = json.loads(line)
                if not isinstance(event, dict) or "error" in event:
                    decode_reply(line)
                yield line


class RemoteWorkshops:
    def __init__(self, path):
        self.path = path

    def _call(self, op, *, data=None, **args):
        with _exchange(self.path, op, args, data) as (reader, _):
            result = decode_reply(read_line(reader))
            if op == "card" and result is not None:
                if result is not True:
                    raise ValueError("Expected a card frame.")
                return read_frame(reader, limit=MAX_CARD_BYTES)
            return result

    @contextmanager
    def activity(self, workshop_id, *, poll=False):
        args = {"workshop_id": workshop_id, "poll": poll}
        with _exchange(self.path, "activity", args) as (reader, sock):
            decode_reply(read_line(reader))
            try:
                yield
            finally:
                # Wait until the worker has recorded the end of this request.
                with suppress(OSError):
                    sock.shutdown(socket.SHUT_WR)
                    read_line(reader)

    def create(self, workshop_id, sender_name, *, remaining=None, owner=False, takeback_token=None):
        expires = remaining() if remaining is not None else None
        args = dict(workshop_id=workshop_id, sender_name=sender_name, expires_in=expires)
        if owner is not False:
            args["owner"] = owner
        if takeback_token is not None:
            if owner is not True:
                raise ValueError("Only owner workshops have a chat session.")
            args["takeback_token"] = takeback_token
        return self._call("create", **args)

    def is_owner(self, workshop_id):
        result = self._call("is_owner", workshop_id=workshop_id)
        if type(result) is not bool:
            raise ValueError("Expected an owner flag.")
        return result

    def put_picture(self, workshop_id, png, *, photo_size=None):
        if photo_size is not None:
            width, height = photo_size
            return self._call(
                "put_photo", workshop_id=workshop_id, width=width, height=height, data=png
            )
        return self._call("put_picture", workshop_id=workshop_id, data=png)

    def grant(self, workshop_id):
        return self._call("grant", workshop_id=workshop_id)

    def approve(self, workshop_id, request_id):
        return self._call("approve", workshop_id=workshop_id, request_id=request_id)

    def take_back(self, workshop_id):
        return self._call("take_back", workshop_id=workshop_id)

    def card(self, workshop_id, card_id):
        return self._call("card", workshop_id=workshop_id, card_id=card_id)

    def receipt(self, workshop_id):
        return self._call("receipt", workshop_id=workshop_id)

    def events(self, workshop_id):
        return _Events(self.path, workshop_id)

    def status(self):
        return self._call("status")

    def numbers(self):
        return self._call("numbers")
