"""Scripted test double for browser tests only. It is never used by the product."""

import secrets
import time
from dataclasses import dataclass, field
from functools import cache
from threading import Lock, Thread

from services.api.app import ApiApp
from services.api.events import EventLog
from services.api.service import PhotoRefused, UnknownRequest, WrongState
from services.api.session import Sessions
from services.renderer_py.card_core import render_core
from services.renderer_py.render import approved_recipe, digest, grant, render
from services.workshop.config import Config

ORIGIN = "http://127.0.0.1:5179"
TEMPLATES = ("globe-v1", "foil-v1", "post-v1")
HELPERS = ("helper-1", "helper-2", "helper-3")
# The same order as a real workshop: two cards for each helper, then the two plain items.
CARDS = {h: (f"c{2 * i + 1}", f"c{2 * i + 2}") for i, h in enumerate(HELPERS)}
PLAIN = {"c7": ("helper-1", "envelope-v1"), "c8": ("helper-2", "tag-v1")}
FAILS = "c6"  # One rebuild fails, so a test sees both results.
OPEN = "c4"  # This download is still open when the visitor takes the picture back.
WITHDRAWAL = 2  # The grant is revision 1.


PICTURE_CARDS = {
    card: TEMPLATES[(index + offset) % len(TEMPLATES)]
    for index, cards in enumerate(CARDS.values())
    for offset, card in enumerate(cards)
}


@cache
def _draw(template, picture=None):
    """Draw the real card, so that a browser test shows what a visitor gets."""
    recipe = approved_recipe(template)
    if picture is None:
        return render_core(recipe) if template in TEMPLATES else render(recipe, {})
    key = digest(picture)
    return render(grant(recipe, key), {key: picture})


@dataclass
class _Workshop:
    sender: str | None
    owner: bool = False
    model_passed: bool = False
    log: EventLog = field(default_factory=EventLog)
    lock: Lock = field(default_factory=Lock)
    pending: dict[str, str] = field(default_factory=dict)
    working: dict[str, str] = field(default_factory=dict)
    approved: set[str] = field(default_factory=set)
    deadline: float = 0
    stopped: list[str] = field(default_factory=list)
    sent: str | None = None
    rows: list[dict] = field(default_factory=list)
    rebuilt: dict[str, str] = field(default_factory=dict)  # The template of each new card.
    picture: bytes = b""
    step: str = "new"

    def expire(self):
        if self.step == "granting" and time.monotonic() >= self.deadline:
            for helper in self.pending.values():
                del self.working[helper]
            self.pending.clear()
            if not self.working:
                self.step = "ready"

    def move(self, *before, after):
        self.expire()
        if self.step not in before:
            raise WrongState
        self.step = after


class ScriptedWorkshops:
    def __init__(self, delay: float, approval_timeout: float):
        self.delay = delay
        self.approval_timeout = approval_timeout
        self.workshops: dict[str, _Workshop] = {}

    def create(self, workshop_id, sender_name, *, remaining=None, owner=False, takeback_token=None):
        work = _Workshop(sender_name, owner)
        if owner:
            work.log.append("owner.started", {})
            check = self.owner_model_check()
            work.model_passed = check["passed"]
            work.log.append("owner.model_check", check)
        self.workshops[workshop_id] = work

    def is_owner(self, workshop_id):
        return workshop_id in self.workshops and self.workshops[workshop_id].owner

    def owner_model_check(self):
        return {"passed": True, "model": "scripted", "elapsed_ms": 0}

    def owner_ready(self, workshop_id):
        return self.workshops[workshop_id].model_passed, "model_check"

    def put_picture(self, workshop_id, png, *, photo_size=None):
        work = self.workshops[workshop_id]
        with work.lock:
            if photo_size is None and work.owner and work.model_passed:
                raise WrongState
            if photo_size is not None:
                if not work.owner:
                    raise WrongState
                ready, reason = self.owner_ready(workshop_id)
                if not ready:
                    work.log.append("owner.photo_refused", {"reason": reason})
                    raise PhotoRefused(reason)
            work.move("new", after="picture")
            work.picture = png
            if photo_size is not None:
                width, height = photo_size
                work.log.append("owner.photo_accepted", {"width": width, "height": height})
        return "drawing"

    def grant(self, workshop_id):
        work = self.workshops[workshop_id]
        with work.lock:
            work.move("picture", after="granting")
            work.log.append("workshop.ready", {"helpers": list(HELPERS)})
            for helper, cards in CARDS.items():
                for card in cards:
                    template = PICTURE_CARDS[card]
                    work.log.append(
                        "card.queued",
                        dict(card=card, helper=helper, template=template, picture=True),
                    )
            for card, (helper, template) in PLAIN.items():
                work.log.append(
                    "card.queued",
                    dict(card=card, helper=helper, template=template, picture=False),
                )
            work.deadline = time.monotonic() + self.approval_timeout
            for helper in HELPERS:
                request = secrets.token_urlsafe(12)
                work.pending[request] = helper
                work.working[helper] = CARDS[helper][0]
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
            for card in CARDS[helper]:
                work.working[helper] = card
                if card == OPEN:
                    break
                for name in ("card.fetching", "card.made"):
                    work.log.append(name, {"card": card, "helper": helper})
                if not work.sent:
                    work.sent = card
                    released = {"card": card, "recipient": "mock-recipient"}
                    work.log.append("card.released", released)
            else:
                del work.working[helper]
            if not work.working:
                work.step = "ready"
        return {"approved": True}

    def take_back(self, workshop_id):
        work = self.workshops[workshop_id]
        with work.lock:
            work.move("granting", "ready", after="taking_back")
            work.pending.clear()
            work.stopped = list(work.working.values())
            for helper, card in work.working.items():
                work.log.append("card.failed", {"card": card, "helper": helper})
        Thread(target=self._withdraw, args=(work,), daemon=True).start()
        return {"status": "complete", "revision": WITHDRAWAL}

    def _withdraw(self, work):
        work.log.append("takeback.committed", {"revision": WITHDRAWAL})
        for helper in HELPERS:
            time.sleep(self.delay)
            work.log.append("policy.loaded", {"helper": helper})
        for helper in HELPERS:
            time.sleep(self.delay)
            download = "download.cut" if OPEN in CARDS[helper] else "download.none_open"
            for name in (download, "fetch.denied", "regrant.refused"):
                work.log.append(name, {"helper": helper})
        for card in (card for cards in CARDS.values() for card in cards):
            if card == work.sent:
                continue
            time.sleep(self.delay)
            with work.lock:
                version = 2 * len(CARDS) + len(PLAIN) + len(work.rows) + 1
                new = f"c{version}"
                passed = card != FAILS
                work.rows.append(
                    dict(
                        withdrawal_revision=WITHDRAWAL,
                        old_version_id=int(card[1:]),
                        replacement_version_id=version,
                        sent_revision=WITHDRAWAL if passed else None,
                        release_check=passed,
                        status="passed" if passed else "failed",
                    )
                )
                data = {"card": new, "replaces": card}
                if passed:
                    work.rebuilt[new] = PICTURE_CARDS[card]
                    work.log.append("card.rebuilt", data)
                else:
                    work.log.append("card.not_rebuilt", dict(data, reason="failed"))
        with work.lock:
            work.move("taking_back", after="done")
            work.log.append("receipt.ready", {"status": "complete"})

    def receipt(self, workshop_id):
        work = self.workshops[workshop_id]
        with work.lock:
            work.expire()
            result = {"sender_name": work.sender, "state": work.step}
            if work.step == "done":
                sent = []
                states = {
                    card: dict(state="already_sent") for cards in CARDS.values() for card in cards
                }
                for card, (_, template) in PLAIN.items():
                    states[card] = dict(template=template, state="unchanged")
                if work.sent:
                    sent.append(dict(version_id=int(work.sent[1:]), sent_revision=1))
                for row in work.rows:
                    old = f"c{row['old_version_id']}"
                    new = f"c{row['replacement_version_id']}"
                    state = dict(state="rebuilt")
                    if row["status"] == "failed":
                        state = dict(state="not_rebuilt", reason="failed")
                    states[new] = state
                    states[old] = dict(state="failed") if old in work.stopped else state
                failed = len(work.rows) - len(work.rebuilt)
                result.update(
                    takeback="complete",
                    clean_recipes={k: approved_recipe(v) for k, v in work.rebuilt.items()},
                    cards=[dict(card=card, **state) for card, state in states.items()],
                    N=len(work.rows),
                    K=len(work.rebuilt),
                    F=failed,
                    failed=failed,
                    pending=0,
                    unverified=0,
                    rows=work.rows,
                    D=0,
                    S=len(sent),
                    S_rows=sent,
                    U=len(PLAIN),
                    U_changed=0,
                    U_unknown=0,
                    U_candidates=[int(card[1:]) for card in PLAIN],
                    U_rows=[],
                )
            return result

    def card(self, workshop_id, card_id):
        work = self.workshops[workshop_id]
        with work.lock:
            if card_id in PLAIN and work.step not in ("new", "picture"):
                return _draw(PLAIN[card_id][1])
            if card_id == work.sent:
                return _draw(PICTURE_CARDS[card_id], work.picture)
            if card_id in work.rebuilt:
                return _draw(work.rebuilt[card_id])
            return None

    def events(self, workshop_id):
        return self.workshops[workshop_id].log

    def status(self):
        return {"workshops_open": len(self.workshops)}

    def numbers(self):
        rooms = list(self.workshops.values())
        return {
            **self.status(),
            "cards_made": sum(2 * len(work.approved) for work in rooms),
            "takebacks_completed": sum(work.step == "done" for work in rooms),
        }


def make_app(delay: float = 0.15, approval_timeout: float = Config.approval_timeout) -> ApiApp:
    service = ScriptedWorkshops(delay, approval_timeout)
    return ApiApp(service, Sessions(secrets.token_bytes(32)), ORIGIN)


if __name__ == "__main__":
    make_app().serve("127.0.0.1", 8787)
