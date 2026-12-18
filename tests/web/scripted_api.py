"""Scripted test double for browser tests only. It is never used by the product."""

import secrets
import struct
import time
import zlib
from dataclasses import dataclass, field
from threading import Event, Lock, Thread

from services.api.app import ApiApp
from services.api.events import EventLog
from services.api.service import Busy, WrongState
from services.api.session import Sessions

ORIGIN = "http://127.0.0.1:5179"
CARDS = ("star", "tree", "bell")
UNSENT = CARDS[:2]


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
    granted: Event = field(default_factory=Event)
    released: set[str] = field(default_factory=set)
    step: str = "open"

    def move(self, before, after):
        with self.lock:
            if self.step != before:
                raise WrongState
            self.step = after


class ScriptedWorkshops:
    def __init__(self, delay: float):
        self.delay = delay
        self.workshops: dict[str, _Workshop] = {}
        self.png = _png()

    def create(self, workshop_id, sender_name, *, remaining=None):
        self.workshops[workshop_id] = _Workshop(sender_name)

    def put_picture(self, workshop_id, png):
        self.workshops[workshop_id].move("open", "picture")
        return "drawing"

    def grant(self, workshop_id):
        work = self.workshops[workshop_id]
        work.move("picture", "grant")
        work.log.append("grant.loaded", {})
        Thread(target=self._make, args=(work,), daemon=True).start()
        return {"granted": True}

    def _make(self, work):
        for card in CARDS:
            data = {"card_id": card, "helper": "printer"}
            for name in ("card.queued", "card.fetching", "card.made", "card.released"):
                time.sleep(self.delay)
                if name == "card.released":
                    with work.lock:
                        work.released.add(card)
                work.log.append(name, data)
        work.granted.set()

    def take_back(self, workshop_id):
        work = self.workshops[workshop_id]
        work.move("grant", "takeback")
        Thread(target=self._withdraw, args=(work,), daemon=True).start()
        return {"accepted": True}

    def _withdraw(self, work):
        work.granted.wait()
        work.log.append("takeback.committed", {})
        for name in ("policy.loaded", "download.cut", "fetch.denied", "regrant.refused"):
            time.sleep(self.delay)
            work.log.append(name, {"helper": "printer", "card_id": CARDS[0]})
        for card in UNSENT:
            time.sleep(self.delay)
            work.log.append("card.rebuilt", {"card_id": card, "helper": "printer"})
        time.sleep(self.delay)
        work.move("takeback", "ready")
        work.log.append("receipt.ready", {})

    def receipt(self, workshop_id):
        work = self.workshops[workshop_id]
        with work.lock:
            if work.step != "ready":
                raise Busy
        return {
            "sender_name": work.sender,
            "totals": {"rebuilt": len(UNSENT), "already_sent": len(CARDS) - len(UNSENT)},
        }

    def card(self, workshop_id, card_id):
        work = self.workshops[workshop_id]
        with work.lock:
            return self.png if card_id in work.released else None

    def events(self, workshop_id):
        return self.workshops[workshop_id].log

    def status(self):
        return {"ready": True}

    def numbers(self):
        return {"made": sum(len(work.released) for work in self.workshops.copy().values())}


def make_app(delay: float = 0.15) -> ApiApp:
    return ApiApp(ScriptedWorkshops(delay), Sessions(secrets.token_bytes(32)), ORIGIN)


if __name__ == "__main__":
    make_app().serve("127.0.0.1", 8787)
