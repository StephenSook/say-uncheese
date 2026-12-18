"""Scripted test double for browser tests only. It is never used by the product."""

import secrets
import struct
import time
import zlib
from dataclasses import dataclass, field
from threading import Lock, Thread

from services.api.app import ApiApp
from services.api.events import EventLog
from services.api.service import UnknownRequest, WrongState
from services.api.session import Sessions

ORIGIN = "http://127.0.0.1:5179"
TEMPLATES = ("globe-v1", "foil-v1", "post-v1")
HELPERS = ("helper-1", "helper-2", "helper-3")
CARDS = dict(zip(HELPERS, ("c1", "c2", "c3"), strict=True))


def _png():
    def chunk(name, data):
        checksum = struct.pack(">I", zlib.crc32(name + data))
        return struct.pack(">I", len(data)) + name + data + checksum

    header = struct.pack(">IIBBBBB", 16, 16, 8, 2, 0, 0, 0)
    pixels = (b"\0" + bytes((20, 100, 60)) * 16) * 16
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(pixels))
        + chunk(b"IEND", b"")
    )


@dataclass
class _Workshop:
    sender: str | None
    log: EventLog = field(default_factory=EventLog)
    lock: Lock = field(default_factory=Lock)
    pending: dict[str, str] = field(default_factory=dict)
    approved: set[str] = field(default_factory=set)
    deadline: float = 0
    sent: str | None = None
    rebuilt: dict[str, str] = field(default_factory=dict)
    step: str = "new"

    def expire(self):
        if self.step == "granting" and time.monotonic() >= self.deadline:
            self.pending.clear()
            self.step = "ready"

    def move(self, before, after):
        self.expire()
        if self.step != before:
            raise WrongState
        self.step = after


class ScriptedWorkshops:
    def __init__(self, delay: float, approval_timeout: float):
        self.delay = delay
        self.approval_timeout = approval_timeout
        self.workshops: dict[str, _Workshop] = {}
        self.png = _png()

    def create(self, workshop_id, sender_name, *, remaining=None):
        self.workshops[workshop_id] = _Workshop(sender_name)

    def put_picture(self, workshop_id, png):
        work = self.workshops[workshop_id]
        with work.lock:
            work.move("new", "picture")
        return "drawing"

    def grant(self, workshop_id):
        work = self.workshops[workshop_id]
        with work.lock:
            work.move("picture", "granting")
            work.log.append("workshop.ready", {"helpers": list(HELPERS)})
            for helper, template in zip(HELPERS, TEMPLATES, strict=True):
                work.log.append(
                    "card.queued",
                    dict(card=CARDS[helper], helper=helper, template=template, picture=True),
                )
            work.deadline = time.monotonic() + self.approval_timeout
            for helper in HELPERS:
                request = secrets.token_urlsafe(12)
                work.pending[request] = helper
                work.log.append(
                    "access.requested",
                    dict(
                        request=request,
                        helper=helper,
                        method="GET",
                        host="picture.invalid",
                        path="/p/drawing",
                        binary="/bin/fetch",
                    ),
                )
        return {"granted": True}

    def approve(self, workshop_id, request_id):
        work = self.workshops[workshop_id]
        with work.lock:
            if request_id in work.approved:
                return {"approved": True}
            work.expire()
            if request_id not in work.pending:
                raise UnknownRequest
            helper = work.pending.pop(request_id)
            work.approved.add(request_id)
            work.log.append("grant.loaded", {"request": request_id, "helper": helper})
            card = CARDS[helper]
            for name in ("card.fetching", "card.made"):
                work.log.append(name, {"card": card, "helper": helper})
            if not work.sent:
                work.sent = card
                work.log.append("card.released", {"card": card, "recipient": "mock-recipient"})
            if not work.pending:
                work.step = "ready"
        return {"approved": True}

    def take_back(self, workshop_id):
        work = self.workshops[workshop_id]
        with work.lock:
            work.move("ready", "taking_back")
        Thread(target=self._withdraw, args=(work,), daemon=True).start()
        return {"accepted": True}

    def _withdraw(self, work):
        work.log.append("takeback.committed", {"revision": 1})
        for helper in HELPERS:
            time.sleep(self.delay)
            work.log.append("policy.loaded", {"helper": helper})
        for helper, card in CARDS.items():
            download = "download.cut" if helper == "helper-2" else "download.none_open"
            for name in (download, "fetch.denied", "regrant.refused"):
                work.log.append(name, {"helper": helper})
            if card == work.sent:
                work.log.append("card.none_unsent", {"helper": helper})
        for card in CARDS.values():
            if card == work.sent:
                continue
            time.sleep(self.delay)
            with work.lock:
                new = f"c{len(CARDS) + len(work.rebuilt) + 1}"
                work.rebuilt[card] = new
                work.log.append("card.rebuilt", {"card": new, "replaces": card})
        with work.lock:
            work.move("taking_back", "done")
            work.log.append("receipt.ready", {"status": "complete"})

    def receipt(self, workshop_id):
        work = self.workshops[workshop_id]
        with work.lock:
            work.expire()
            result = {"sender_name": work.sender, "state": work.step}
            if work.step == "done":
                result["takeback"] = "complete"
                result["totals"] = {
                    "rebuilt": len(work.rebuilt),
                    "already_sent": int(work.sent is not None),
                }
                result["cards"] = [
                    {"card": card, "state": "sent" if card == work.sent else "rebuilt"}
                    for card in (*CARDS.values(), *work.rebuilt.values())
                ]
            return result

    def card(self, workshop_id, card_id):
        work = self.workshops[workshop_id]
        with work.lock:
            if card_id == work.sent or card_id in work.rebuilt.values():
                return self.png
            return None

    def events(self, workshop_id):
        return self.workshops[workshop_id].log

    def status(self):
        return {"workshops_open": len(self.workshops)}

    def numbers(self):
        rooms = list(self.workshops.values())
        return {
            **self.status(),
            "cards_made": sum(len(work.approved) for work in rooms),
            "takebacks_completed": sum(work.step == "done" for work in rooms),
        }


def make_app(delay: float = 0.15, approval_timeout: float = 30) -> ApiApp:
    service = ScriptedWorkshops(delay, approval_timeout)
    return ApiApp(service, Sessions(secrets.token_bytes(32)), ORIGIN)


if __name__ == "__main__":
    make_app().serve("127.0.0.1", 8787)
