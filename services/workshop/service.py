"""Keep one private ledger and one environment per visitor workshop."""

import errno
import fcntl
import json
import logging
import math
import os
import re
import secrets
import shutil
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import dataclass
from functools import partial
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile, mkdtemp
from threading import Condition, Thread, Timer

from services.api.events import EventLog
from services.api.service import (
    Busy,
    PhotoRefused,
    PhotoTooLarge,
    UnknownCard,
    UnknownRequest,
    WrongState,
)
from services.api.session import SlotBusy
from services.broker.helpers import ASSET, Decision
from services.broker.openclaw_profile import remove_sessions
from services.broker.takeback import _write_private, current_facts, current_progress
from services.ledger import Ledger
from services.ledger.withdrawn_rules import concrete_binary
from services.picture.server import PictureApp
from services.renderer_py.greetings import is_approved, with_greeting
from services.renderer_py.render import CARDS, TEMPLATES, approved_recipe

from .config import Config
from .environment import AccessRequest, CardRequest, Environment, PartialBoot

_LOG = logging.getLogger(__name__)


def _failure(exc: BaseException) -> str:
    """Name a failure for the worker journal from fixed labels only.

    Exception text can carry gateway diagnostics or private values, so only
    type names, errno names and the boot step set by our own code are kept.
    """
    parts = []
    seen = set()
    while exc is not None and id(exc) not in seen and len(parts) < 4:
        seen.add(id(exc))
        part = type(exc).__name__
        code = exc.errno if isinstance(exc, OSError) else None
        if isinstance(code, int) and code in errno.errorcode:
            part += " " + errno.errorcode[code]
        step = getattr(exc, "boot_step", None)
        if isinstance(step, str) and re.fullmatch(r"[a-z][a-z0-9 -]{0,40}", step):
            part += " at " + step
        parts.append(part)
        exc = exc.__cause__ or exc.__context__
    return " <- ".join(parts)


_WORKER_TIMEOUT = 0.1
_TEARDOWN_TIMEOUT = 0.1
_RETRY_DELAY = 0.5
# Bound each wait for helper startup or shutdown on the visitor's request.
_TAKEBACK_WAIT = 2.0
# Queued cards reach their helpers as soon as the two plain items are drawn.
_HANDOUT_WAIT = 10.0
# An unused room that has not started by now is stopped, so it cannot hold the only slot.
_SPARE_START = 300.0

_HELPERS = {"helper-1", "helper-2", "helper-3"}
# What a helper's tile can show while the take-back runs.
_COMMITS = {"takeback.committed", "takeback.resumed", "takeback.repeat"}
_HELPER_STEPS = {
    "policy.loaded",
    "download.cut",
    "download.none_open",
    "download.not_cut",
    "fetch.not_denied",
    "fetch.could_not_check",
    "regrant.allowed",
    "regrant.could_not_check",
    "fetch.denied",
    "regrant.refused",
}


@dataclass
class _Draft:
    deadline: float
    approved: bool = False


# The IDs put_picture makes: URL-safe, alphanumeric first, as long as the origin requires.
_ORIGIN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{21,99}")


def _withdraw_origin(root, origin_id):
    """Close the origin to new requests, then remove the picture and any half-written copy.

    Safe to repeat, and safe when the origin folder was never made (a crash before the
    first upload reached it).
    """
    path = PictureApp(root)._path(origin_id)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.with_suffix(".gone").touch(mode=0o600)
    path.unlink(missing_ok=True)
    path.with_suffix(".part").unlink(missing_ok=True)


# The visitor waits for the workshop in these states, so it never counts as idle.
_WORKING = ("granting", "taking_back")


class _RoomLog(EventLog):
    def __init__(self, activity):
        super().__init__()
        self.activity = activity

    def stream(self, after, wait, *, clock=time.monotonic):
        try:
            with self.activity(log=self, poll=True):
                yield from super().stream(after, wait, clock=clock)
        except WrongState:
            # A caller may still hold a log after its workshop expired.
            return


class _Workshop:
    def __init__(self, wid, sender, config, path, env, remaining, helper_count=3):
        self.wid = wid
        self.sender = sender
        self.config = config
        self.path = path
        self.env = env
        self.remaining = remaining
        self.expected = sorted(_HELPERS)[:helper_count]
        self.active = 0
        self.idle_until = 0.0
        self.touch = lambda: None  # The registry owns the idle clock.
        self.state = "new"
        self.changed = Condition()
        self.expired = False
        self.timer = None
        self.teardown_thread = None
        self.retired = False
        self.keep_ledger = False
        self.marker = path.parent / "teardown.json"
        self.origin_id = ""
        self.digest = ""
        self.helpers = []
        self.pending: dict[str, _Draft] = {}
        self.seen: set[str] = set()
        self.approved: set[str] = set()
        self.approved_requests: set[str] = set()
        self.picture_versions: dict[str, set[int]] = {}
        self.versions: list[int] = []
        self.plain: dict[int, str] = {}  # The template of each item without the picture.
        # The last take-back step of each kind, by helper, and each withdrawal, by revision.
        self.shown: dict[tuple[str, str | int], str] = {}
        self.failed: set[int] = set()
        self.in_flight: dict[int, str] = {}
        self.released: dict[str, bytes] = {}
        self.channel = None
        self.telegram = None
        self.made = 0
        self.completed = False
        self.result = {}
        self.queued = False  # True once the cards exist that the helpers will make.
        self.handed: set[str] = set()  # The helpers that were given a card.
        self.boot_result: Future[list[str]] | None = None
        self.worker = Thread(target=self.run, daemon=True)

    def require(self, *states):
        if self.state not in states or self.expired or self.remaining() <= 0:
            raise WrongState

    def can_make_cards(self):
        return self.state == "granting" and not self.expired and self.remaining() > 0

    def decide(self, helper: str, request: AccessRequest) -> Decision:
        key = request.request_id
        with self.changed:
            if self.state != "granting":
                return Decision(False, f"takeback:{self.wid}")
            self.require("granting")
            if (
                not isinstance(key, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", key)
                or key in self.seen
                or request.helper != helper
                or request.method != "GET"
                or request.host != self.config.picture_host
                or request.path != f"/p/{self.origin_id}"
                or not concrete_binary(request.binary)
                or self.digest in key
                or self.digest in request.binary
            ):
                raise ValueError("Expected a fresh draft for this helper and picture.")
            self.seen.add(key)
            timeout = min(self.remaining(), self.config.approval_timeout)
            draft = self.pending[key] = _Draft(time.monotonic() + timeout)
            self.log.append("access.requested", request.public())
            self.changed.wait_for(
                lambda: draft.approved or self.expired or self.state != "granting", timeout
            )
            del self.pending[key]
            if self.state != "granting":
                return Decision(False, f"takeback:{self.wid}")
            if draft.approved and not self.expired and self.remaining() > 0:
                self.approved.add(helper)
                self.log.append("grant.loaded", {"request": key, "helper": helper})
                return Decision(True, f"person:visitor:{self.wid}")
            return Decision(False, f"timeout:{self.wid}")

    def approve(self, key):
        with self.changed:
            if key in self.approved_requests:
                return {"approved": True}
            draft = self.pending.get(key)
            if not draft and key in self.seen:
                raise UnknownRequest
            self.require("granting")
            if not draft or time.monotonic() >= draft.deadline:
                raise UnknownRequest
            self.approved_requests.add(key)
            draft.approved = True
            self.changed.notify_all()
            return {"approved": True}

    def queue(self, ledger, helper, template, picture):
        version = ledger.queue(template, [self.digest] if picture else [], ledger.revision)
        self.versions.append(version)
        if picture:
            self.picture_versions.setdefault(helper, set()).add(version)
            self.announce(version, helper, template, picture)
        else:
            # The page downloads a plain item as soon as it hears of it, so the caller
            # announces it only after the release.
            self.plain[version] = template
        return version

    def announce(self, version, helper, template, picture):
        self.log.append(
            "card.queued",
            dict(card=f"c{version}", helper=helper, template=template, picture=picture),
        )

    def release(self, ledger, version):
        card = f"c{version}"
        fence = ledger.authorize(version, ledger.revision)
        self.released[card] = ledger.send(version, fence)

    def record_chat(self, fact):
        self.telegram = fact
        self.log.append("owner.telegram", fact)
        _write_private(self.path.with_name("telegram.json"), json.dumps(fact).encode())

    def prepare(self):
        jobs = {}
        with closing(Ledger(self.path)) as ledger:
            with self.changed:
                if not self.can_make_cards():
                    return
                self.queued = True
                for index, helper in enumerate(self.helpers):
                    jobs[helper] = []
                    for offset in range(2):
                        template = CARDS[(index + offset) % len(CARDS)]
                        version = self.queue(ledger, helper, template, True)
                        jobs[helper].append(
                            CardRequest(version, helper, template, self.origin_id, self.digest)
                        )
            plain = [t for t in TEMPLATES if t not in CARDS]
            for helper, template in zip(self.helpers, plain, strict=False):
                # Draw first. A plain item needs no version to draw.
                data = self.env.render_plain(template)
                with self.changed:
                    if not self.can_make_cards():
                        return
                    version = self.queue(ledger, helper, template, False)
                    ledger.render(version, lambda _, data=data: data)
                    ledger.collect(version)
                    self.release(ledger, version)
                    self.announce(version, helper, template, False)
        return jobs

    def make(self, jobs):
        for job in jobs:
            send = None
            with self.changed:
                if not self.can_make_cards():
                    return
                self.failed.add(job.version)
                self.in_flight[job.version] = job.helper
                self.handed.add(job.helper)
                self.changed.notify_all()
            try:
                outcome = self.env.make_card(job, partial(self.decide, job.helper))
            except Exception:
                with self.changed:
                    if not self.can_make_cards():
                        return
                    del self.in_flight[job.version]
                raise
            with self.changed:
                if not self.can_make_cards():
                    return
                del self.in_flight[job.version]
                fields = dict(card=f"c{job.version}", helper=job.helper)
                if outcome.fetched:
                    self.log.append("card.fetching", fields)
                if (
                    outcome.error is not None
                    or not outcome.card_bytes
                    or not outcome.fetched
                    or job.helper not in self.approved
                ):
                    self.log.append("card.failed", fields)
                    continue
                # Serialize the first release. SQLite connections stay on their own thread.
                with closing(Ledger(self.path)) as ledger:
                    ledger.render(job.version, lambda _, result=outcome: result.card_bytes)
                    ledger.collect(job.version)
                    self.failed.discard(job.version)
                    self.made += 1
                    self.log.append("card.made", fields)
                    if self.made == 1:
                        self.release(ledger, job.version)
                        self.log.append(
                            "card.released", dict(card=fields["card"], recipient="mock-recipient")
                        )
                        if self.channel is not None and self.telegram is None:
                            send = partial(self.channel.send, self.released[fields["card"]])
            # The hook must see a concurrent take-back while the CLI is running.
            if send is not None:
                fact = send()
                with self.changed:
                    self.record_chat(fact)

    def run(self):
        try:
            with self.changed:
                self.require("granting")
            try:
                if self.boot_result is None:
                    helpers = self.env.boot()
                else:
                    helpers = self.boot_result.result()
                    # A late scene request must pass the live boot policy check.
                    if os.path.lexists(self.path.with_name("core-scene.yaml")):
                        self.env.boot()
            except PartialBoot as exc:
                with self.changed:
                    self.helpers = list(dict.fromkeys(exc.helpers))
                raise
            with self.changed:
                self.require("granting")
                # Keep known helpers for withdrawal even after a partial boot.
                self.helpers = list(dict.fromkeys(helpers))
                if sorted(helpers) != self.expected:
                    raise ValueError("Boot must return each workshop helper once.")
                self.log.append("workshop.ready", {"helpers": self.helpers})
                self.changed.notify_all()
            jobs = self.prepare()
            if jobs:
                with ThreadPoolExecutor(max_workers=len(helpers)) as pool:
                    list(pool.map(self.make, jobs.values()))
        except Exception as exc:
            # Never put gateway diagnostics in the event stream. The journal
            # gets fixed labels so an operator can find the failing step.
            _LOG.warning("Workshop run failed (%s).", _failure(exc))
            final = "failed"
        else:
            final = "ready"
        with self.changed:
            if self.state == "granting":
                # The idle time starts now. A sleeping page may not have asked for minutes.
                self.touch()
                self.state = final
                self.changed.notify_all()
                if final == "failed":
                    self.try_close_chat()

    def rebuild(self, ledger, revision, outcomes):
        accounting = ledger.accounting(self.digest, revision)
        pairs = {
            (r["replacement_version_id"], r["old_version_id"]): r["status"]
            for r in accounting["rows"]
        }
        releases = {}
        clean_recipes = {}
        states = {}
        events = []
        for item in outcomes:
            status = pairs.pop((item.version, item.replaces))
            card = f"c{item.version}"
            data = item.card_bytes
            if (
                status == "passed"
                and data
                and not item.reason
                and not ledger.manifest(item.version)
                and sha256(data).hexdigest() == ledger.version_digest(item.version)
            ):
                releases[card] = data
                # Original and replacement rows can share the same state. Only the
                # released replacement ID may have a recipe in the receipt.
                (template,) = ledger.db.execute(
                    "SELECT card FROM versions WHERE id=?", (item.version,)
                ).fetchone()
                saved = ledger.pinned_recipe(template, self.digest)
                if saved:
                    recipe = json.loads(saved)
                    if (
                        is_approved(recipe)
                        and recipe["template"] == template
                        and not recipe["assets"]
                    ):
                        clean_recipes[card] = recipe
                state = dict(state="rebuilt")
                events.append(("card.rebuilt", dict(card=card, replaces=f"c{item.replaces}")))
            else:
                reason = status if status in ("failed", "pending") else "unverified"
                missed = dict(card=card, replaces=f"c{item.replaces}", reason=reason)
                events.append(("card.not_rebuilt", missed))
                state = dict(state="not_rebuilt", reason=reason)
            states[item.version] = state
            states[item.replaces] = dict(state="failed") if item.replaces in self.failed else state
        if pairs:
            raise ValueError("Missing replacement outcomes.")
        for row in accounting["U_rows"]:
            version = row["version_id"]
            if version in self.plain:
                states[version] = dict(template=self.plain[version], state=row["status"])
        cards = []
        for version in self.versions + [r["replacement_version_id"] for r in accounting["rows"]]:
            state = states.get(version) or dict(state=ledger.card_state(version))
            cards.append(dict(card=f"c{version}", **state))
        accounting["clean_recipes"] = clean_recipes
        return accounting, releases, events, cards

    def show(self, row):
        """Show a step of the running take-back once, as soon as the broker has saved it.

        A second policy makes the helper's earlier facts old. It is shown as another
        policy.loaded, and the facts that follow it are shown again.
        """
        name, helper = row["event"], row.get("helper")
        if row.get("asset") != self.digest or row.get("workshop") != self.wid:
            return
        if name in _COMMITS:
            self.show_commit(row["revision"])
        if helper not in self.helpers:
            return
        if name == "quarantine.repushed":
            name = "policy.loaded"
            self.shown = {k: v for k, v in self.shown.items() if k[1] != helper}
        kind = name.partition(".")[0], helper
        if name in _HELPER_STEPS and not row.get("unsupported") and self.shown.get(kind) != name:
            self.log.append(name, {"helper": helper})
            self.shown[kind] = name  # Only after it is written, or the final pass skips it.

    def show_commit(self, revision):
        # A try can stop right after the ledger's commit. The next one then finds the withdrawal.
        if self.shown.get(("takeback", revision)) is None:
            self.log.append("takeback.committed", {"revision": revision})
            self.shown["takeback", revision] = "takeback.committed"

    def publish(self, outcome, accounting):
        rows = [
            row
            for row in outcome.events
            if row.get("revision") == outcome.revision
            and row.get("asset") == self.digest
            and row.get("workshop") == self.wid
        ]
        sent = {r["version_id"] for r in accounting["S_rows"]}
        for row in current_progress(rows) + current_facts(rows, self.helpers):
            if row["event"] != "card.none_unsent":
                self.show(row)
            elif not self.picture_versions.get(row["helper"], set()) - sent:
                self.log.append("card.none_unsent", {"helper": row["helper"]})

    def remove_origin(self):
        # Each room has one immutable origin ID. Close admission before unlinking.
        with self.changed:
            if self.origin_id:
                _withdraw_origin(self.config.origin_root, self.origin_id)

    def close_chat(self):
        # Revoke the hook's session first. Even a failed unlink must stop the poller.
        try:
            for marker in self.path.parent.glob("chat-su.*"):
                remove_sessions(marker)
        finally:
            if self.channel is not None:
                self.channel.close()
                self.channel = None

    def try_close_chat(self):
        # Withdrawal must proceed even if a file or process needs a cleanup retry.
        try:
            self.close_chat()
            return True
        except Exception as exc:
            _LOG.warning("Chat cleanup failed (%s).", type(exc).__name__)
            return False

    def retire(self):
        # Synchronize with put_picture on this asset only. Never wait for a
        # helper before removing the picture or saving the cleanup request.
        with self.changed:
            if self.retired:
                return
            if self.timer:
                self.timer.cancel()
            self.changed.notify_all()
            try:
                self.try_close_chat()
            finally:
                self.remove_origin()
            self.save_teardown()
            self.retired = True

    def save_teardown(self, keep=None):
        # Once a ledger is marked kept it stays kept: it holds the proof of a take-back.
        keep = self.completed or self.keep_ledger if keep is None else keep
        with NamedTemporaryFile(mode="w", dir=self.path.parent, delete_on_close=False) as record:
            saved = {"workshop": self.wid, "keep_ledger": keep}
            json.dump(saved | {"origin": self.origin_id}, record)
            record.flush()
            os.fsync(record.fileno())
            record.close()
            Path(record.name).replace(self.marker)
        self.keep_ledger = keep

    def withdraw_without_helpers(self):
        rule = dict(
            host=self.config.picture_host, port=443, method="GET", path=f"/p/{self.origin_id}"
        )
        with closing(Ledger(self.path)) as ledger:
            revision = ledger.take_back(self.digest, rule=rule).revision
            self.remove_origin()
            accounting = ledger.accounting(self.digest, revision)
        with self.changed:
            self.state = "failed"
            self.result = dict(**accounting, cards=[], takeback="no_helpers")
            self.show_commit(revision)
            self.log.append("receipt.ready", {"status": "no_helpers"})
            return {"status": "no_helpers", "revision": revision}

    def take_back(self):
        with self.changed:
            if self.state == "granting" and self.queued:
                # A helper without a first card has no record that the checks could read.
                # Let each one get it. Until then nobody can have asked for the picture.
                if not self.changed.wait_for(
                    lambda: (
                        self.handed.issuperset(self.helpers)
                        or self.state != "granting"
                        or self.expired
                    ),
                    min(_HANDOUT_WAIT, self.remaining()),
                ):
                    raise Busy
            self.require("granting", "ready", "failed")
            chat_closed = self.try_close_chat()
            midrun = self.state == "granting"
            fallback = "failed" if midrun else self.state
            self.state = "taking_back"
            # A retry shows its own steps again. The page hears about the withdrawal once.
            self.shown = {k: v for k, v in self.shown.items() if v == "takeback.committed"}
            if midrun:
                # Account for each stopped card now, even if its helper outlives the wait.
                for version, helper in self.in_flight.items():
                    self.log.append("card.failed", dict(card=f"c{version}", helper=helper))
                self.in_flight.clear()
                self.changed.notify_all()
        try:
            # No card was queued, so no helper had the picture's address. Never wait for a
            # start that may hang. The closed state stops this room from queueing one later.
            if not self.queued:
                return self.withdraw_without_helpers()
            outcome = self.env.take_back(
                self.digest, self.origin_id, self.helpers.copy(), self.show
            )
            if outcome.status not in ("complete", "incomplete", "superseded", "already_taken_back"):
                raise ValueError("Unknown take-back status.")
            outcomes = self.env.rebuild(self.digest, outcome.revision)
            with closing(Ledger(self.path)) as ledger, self.changed:
                # Require the withdrawal on this ledger before publishing broker facts.
                accounting, releases, events, cards = self.rebuild(
                    ledger, outcome.revision, outcomes
                )
                completed = outcome.status in ("complete", "already_taken_back")
                if completed:
                    # Keep the proof of this take-back even if the process stops before
                    # retire. Saved before the rebuilt cards and the receipt are published,
                    # so a failed save publishes neither.
                    self.save_teardown(keep=True)
                self.publish(outcome, accounting)
            if midrun:
                # A returning helper needs the condition lock to see the withdrawal.
                self.worker.join(timeout=_TAKEBACK_WAIT)
            with self.changed:
                self.released.update(releases)
                for name, data in events:
                    self.log.append(name, data)
                self.result = dict(**accounting, cards=cards, takeback=outcome.status)
                self.completed = completed
                self.state = "done" if self.completed else fallback
                self.log.append("receipt.ready", {"status": outcome.status})
                return {"status": outcome.status, "revision": outcome.revision}
        except Exception:
            if midrun:
                self.worker.join(timeout=_TAKEBACK_WAIT)
            with self.changed:
                self.state = fallback
            raise
        finally:
            with self.changed:
                if not chat_closed:
                    self.try_close_chat()
                self.changed.notify_all()


class Workshops:
    """One process owns the registry. Only the environment talks to the gateway."""

    def __init__(
        self,
        config: Config,
        factory: Callable[[str, Path], Environment],
        *,
        helper_count: int = 3,
        on_locked: Callable[[], None] | None = None,
    ):
        if type(helper_count) is not int or not 1 <= helper_count <= len(_HELPERS):
            raise ValueError("Expected one to three helpers.")
        self.helper_count = helper_count
        self.config = config
        self.factory = factory
        self.clock = time.monotonic
        self.origin = PictureApp(config.origin_root)
        self._lock = Condition()
        self._creating: set[str] = set()
        self._rooms: dict[str, _Workshop] = {}
        self._made = self._completed = 0

        self._closed = False
        root = config.evidence_root
        self._switch = root / "workshops.off"
        self._spare_switch = root / "ready-room.off"
        self._retry_at = 0
        self._backoff = 60
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Lock before recovery can remove another worker's pictures. Never unlink
        # this file, since a new inode would let a second worker take another lock.
        self._owner = os.open(root / ".worker.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(self._owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("SAY_UNCHEESE_EVIDENCE_ROOT already has a worker.") from None
            # Both the cleanup thread and ready room can create gateway homes.
            if on_locked is not None:
                on_locked()
            self._recover()
            self._requested = bool(self._rooms)
            self._cleaner = Thread(target=self._cleanup, name="workshop-cleanup", daemon=True)
            with self._lock:
                self._cleaner.start()
                self._start_spare()
        except BaseException:
            os.close(self._owner)
            raise

    def _recover(self):
        config = self.config
        for marker in config.evidence_root.glob("tmp*/chat-su.*"):
            try:
                remove_sessions(marker)
            except (OSError, ValueError) as exc:
                _LOG.warning("Chat recovery failed (%s).", type(exc).__name__)
        # Reopen only for teardown. The record never supplies a filesystem path.
        for marker in config.evidence_root.glob("tmp*/teardown.json"):
            if marker.parent.is_symlink() or marker.is_symlink():
                raise ValueError("Expected a private teardown record.")
            saved = json.loads(marker.read_text())
            wid = saved["workshop"]
            origin = saved.get("origin", "")
            if (
                not isinstance(wid, str)
                or wid in self._rooms
                or type(saved["keep_ledger"]) is not bool
                or not isinstance(origin, str)
                or (origin and not _ORIGIN_ID.fullmatch(origin))
            ):
                raise ValueError("Invalid teardown record.")
            # A record written when the picture arrived means the process stopped before
            # its own cleanup: remove the picture now, before anything else can serve it.
            if origin:
                _withdraw_origin(config.origin_root, origin)
            room = _Workshop(wid, None, config, marker.parent / "ledger.db", None, lambda: 0)
            room.origin_id = origin
            room.expired = room.retired = True
            room.keep_ledger = saved["keep_ledger"]
            self._rooms[wid] = room

    def _new_room(self, wid, sender, remaining):
        path = Path(mkdtemp(dir=self.config.evidence_root)) / "ledger.db"
        try:
            Ledger(path).close()
            env = self.factory(wid, path)
            return _Workshop(wid, sender, self.config, path, env, remaining, self.helper_count)
        except BaseException:
            shutil.rmtree(path.parent)
            raise

    def _delay_spare(self, exc):
        _LOG.warning("Ready room failed (%s).", _failure(exc))
        self._retry_at = self.clock() + self._backoff
        self._backoff = min(1800, self._backoff * 2)

    def _warm_spare(self, room):
        try:
            helpers = room.env.boot()
            if sorted(helpers) != room.expected:
                raise PartialBoot(helpers)
        except BaseException as exc:
            with self._lock:
                self._delay_spare(exc)
                room.boot_result.set_exception(exc)
                room.expired = True
                self._wake()
        else:
            with self._lock:
                self._backoff = 60
                self._retry_at = 0
                room.boot_result.set_result(helpers)
                self._wake()

    def _warmup_paused(self):
        return self._spare_switch.exists() or self._switch.exists()

    def _start_spare(self):
        # Only recovery and the cleanup thread call this, under the registry lock.
        if (
            not self.config.ready_room
            or self._closed
            or self._rooms
            or self._creating
            or self.clock() < self._retry_at
            or self._warmup_paused()
        ):
            return
        room = None
        try:
            deadline = self.clock() + self.config.ready_room_seconds
            # The empty ID cannot be a visitor session. Recovery accepts it as a string.
            room = self._new_room("", None, lambda: deadline - self.clock())
            room.state = "spare"
            self._rooms[""] = room
            room.save_teardown()
            # The recorder can pause us while we write the marker.
            if self._warmup_paused():
                room.expired = True
                self._wake()
                return
            room.boot_result = Future()
            room.start_by = self.clock() + _SPARE_START
            Thread(target=self._warm_spare, args=(room,), daemon=True).start()
        except Exception as exc:
            self._delay_spare(exc)
            if room is not None:
                room.boot_result = None
                room.expired = True
                self._wake()

    def _wake(self):
        self._requested = True
        self._lock.notify_all()

    def _touch(self, room):
        room.idle_until = self.clock() + self.config.idle_seconds

    def _release_idle(self):
        # Someone is waiting. End the workshop that has been idle longest, through the
        # same cleanup as a session that ran out. One slot in cleanup is enough.
        if any(room.expired for room in self._rooms.values()):
            return
        now = self.clock()
        # A room sets its idle time before it leaves a working state, so read the state first.
        idle = [
            room
            for room in self._rooms.values()
            if room.state not in _WORKING and not room.active and room.idle_until <= now
        ]
        if idle:
            min(idle, key=lambda room: room.idle_until).expired = True
            self._wake()

    def _deadline(self, room):
        with self._lock:
            if room.expired:
                return
            delay = room.remaining()
            if delay <= 0 or self._closed:
                room.expired = True
                self._wake()
                return
            # The session clock can move independently of the timer.
            room.timer = Timer(delay, self._deadline, args=(room,))
            room.timer.daemon = True
            room.timer.start()

    def _expire(self):
        with self._lock:
            for room in self._rooms.values():
                paused = not room.wid and self._warmup_paused()
                if room.expired or room.remaining() <= 0 or paused:
                    room.expired = True
                    self._wake()

    def _teardown(self, room):
        # Only one call per room can run at a time, even after a timeout.
        while True:
            try:
                if room.env is None:
                    room.env = self.factory(room.wid, room.path)
                room.env.teardown()
                return
            except Exception as exc:
                _LOG.warning("Workshop cleanup failed (%s). Retrying.", type(exc).__name__)
                time.sleep(_RETRY_DELAY)

    def _evict(self, room):
        if room.boot_result is not None and not room.boot_result.done():
            # Teardown must not race the start. Ask for its end on each pass, since a
            # helper can begin its turn after the last request.
            room.env.stop_turns()
            return
        with room.changed:
            starting = room.state == "granting" and room.worker.ident is None
            if starting or room.state == "taking_back":
                return
        if room.worker.ident is not None:
            if room.worker.is_alive():
                # The session is over. A helper's turn could hold the slot for minutes.
                room.env.stop_turns()
            room.worker.join(timeout=_WORKER_TIMEOUT)
            if room.worker.is_alive():
                _LOG.warning("Workshop worker still running. Retrying cleanup.")
                return
        with room.changed:
            room.released.clear()
            # A withdrawal may have finished since the origin was removed.
            if room.completed and not room.keep_ledger:
                room.save_teardown()
        if room.teardown_thread is None:
            thread = Thread(target=self._teardown, args=(room,), daemon=True)
            thread.start()
            room.teardown_thread = thread
            thread.join(timeout=_TEARDOWN_TIMEOUT)
        # A failed origin removal must not strand the environment. Keep the
        # marker and room until retirement and environment cleanup both finish.
        if not room.retired or room.teardown_thread.is_alive():
            return
        if room.keep_ledger:
            room.marker.unlink(missing_ok=True)
        else:
            if room.path.parent.exists():
                shutil.rmtree(room.path.parent)
            if room.origin_id:
                _LOG.info("Removed workshop picture and ledger.")
        with self._lock:
            self._made += room.made
            self._completed += room.completed
            del self._rooms[room.wid]
            if not room.wid and self._retry_at:
                # Count the delay from now, so a visitor who checks again finds a free slot.
                self._retry_at = max(self._retry_at, self.clock() + 60)
            self._lock.notify_all()

    def _cleanup(self):
        # Expired rooms stay in the registry and reserve capacity until cleanup succeeds.
        while True:
            with self._lock:
                if self._closed and not self._creating and not self._rooms:
                    # close() can return before a slow teardown finishes.
                    os.close(self._owner)
                    return
                self._start_spare()
                # Check the operator switch even when there is no visitor traffic.
                watch = self.config.ready_room and (not self._rooms or "" in self._rooms)
                retry = watch or any(room.expired for room in self._rooms.values())
                self._lock.wait_for(lambda: self._requested, _RETRY_DELAY if retry else None)
                spare = self._rooms.get("")
                if spare and spare.boot_result is not None:
                    late = not spare.boot_result.done() and self.clock() >= spare.start_by
                    if late or self._warmup_paused() or spare.remaining() <= 0:
                        spare.expired = True
                self._requested = False
                rooms = [room for room in self._rooms.values() if room.expired]
            for room in rooms:
                try:
                    room.retire()
                except Exception as exc:
                    _LOG.warning("Workshop retirement failed (%s). Retrying.", type(exc).__name__)
            for room in rooms:
                try:
                    self._evict(room)
                except Exception as exc:
                    _LOG.warning("Workshop cleanup failed (%s). Retrying.", type(exc).__name__)

    def close(self):
        """Remove every origin before returning. Bound the wait for helpers."""
        with self._lock:
            self._closed = True
            rooms = list(self._rooms.values())
            for room in rooms:
                room.expired = True
            self._wake()
        errors = []
        for room in rooms:
            try:
                room.retire()
            except OSError as exc:
                errors.append(exc)
        self._cleaner.join(timeout=1)
        if errors:
            raise ExceptionGroup("Workshop retirement failed", errors)

    def _busy(self):
        if self._switch.exists():
            return SlotBusy("paused", 60)
        # Setup and teardown can take longer. These are retry estimates only.
        waits = [(10, "starting")] if self._creating else []
        for room in self._rooms.values():
            if room.expired:
                waits.append((10, "cleanup"))
                continue
            if not room.wid:
                waits.append((10, "starting"))
                continue
            session = room.remaining()
            idle = room.idle_until - self.clock()
            if room.active or room.state in _WORKING or session <= idle:
                waits.append((session, "session"))
            elif idle > 0:  # An overdue one is only still here because another slot is closing.
                waits.append((idle, "idle"))
        # With no estimate left, a workshop ran out of idle time after the last check.
        default = (0, "idle") if self._rooms else (10, "cleanup")
        seconds, reason = min(waits, default=default)
        return SlotBusy(reason, max(1, math.ceil(seconds)))

    def _admit(self, room, owner):
        room.touch = partial(self._touch, room)
        room.touch()
        room.log = _RoomLog(partial(self.activity, room.wid))
        room.owner = owner
        if owner:
            room.model_passed = None
            room.log.append("owner.started", {})
        self._rooms[room.wid] = room
        # The operator can pause admission while creation runs outside the lock.
        if self._switch.exists():
            room.expired = True
            self._wake()
            raise self._busy()
        self._deadline(room)
        if self._closed:
            raise self._busy()

    def _adopt(self, room, wid, sender, remaining, owner):
        # The caller claimed this room under the lock. The gateway check is slow, so it
        # runs without the lock. Nobody else can claim the room meanwhile.
        try:
            healthy = room.env.healthy()
        except Exception:
            healthy = False
        with self._lock:
            # It can have expired during the check. Cleanup may already have removed it.
            if room.expired:
                raise self._busy()
            try:
                if not healthy:
                    raise WrongState
                if room.remaining() <= 0 or self._warmup_paused():
                    raise WrongState
                room.env.adopt(wid)
                room.wid = wid
                room.save_teardown()
            except Exception as exc:
                room.wid = ""
                # A visitor who comes back gets a new room, not another bad spare.
                self._delay_spare(exc)
                room.expired = True
                self._wake()
                raise self._busy() from None
            del self._rooms[""]
            room.sender = sender
            room.remaining = remaining
            room.state = "new"
            self._admit(room, owner)

    def create(self, workshop_id, sender_name, *, remaining=None, owner=False, takeback_token=None):
        if owner is not (takeback_token is not None):
            raise ValueError("Expected a chat token only for an owner workshop.")
        if remaining is None:
            deadline = self.clock() + 1800

            def remaining():
                return deadline - self.clock()

        with self._lock:
            self._expire()
            if (
                self._closed
                or self._switch.exists()
                or not workshop_id
                or workshop_id in self._rooms
                or workshop_id in self._creating
            ):
                raise self._busy()
            spare = self._rooms.get("")
            if spare is not None:
                # A start needs the consent rule of an unused room until its end. Never give
                # a starting room to a visitor.
                started = spare.boot_result is not None and spare.boot_result.done()
                if spare.expired or spare.state != "spare" or not started:
                    raise self._busy()
                spare.state = "claimed"
            elif len(self._rooms) + len(self._creating) >= self.config.workshops_max:
                self._release_idle()
                raise self._busy()
            else:
                self._creating.add(workshop_id)
        if spare is not None:
            self._adopt(spare, workshop_id, sender_name, remaining, owner)
        else:
            try:
                room = self._new_room(workshop_id, sender_name, remaining)
            except BaseException:
                with self._lock:
                    self._creating.remove(workshop_id)
                    self._wake()
                raise
            with self._lock:
                self._creating.remove(workshop_id)
                self._admit(room, owner)
        if owner:
            # Hold this room, never the registry lock, during the upstream request.
            with self.activity(workshop_id) as room:
                try:
                    check = room.env.owner_model_check()
                    with room.changed:
                        room.require("new")
                        room.log.append("owner.model_check", check)
                        room.model_passed = check["passed"]
                        room.channel = room.env.open_chat(takeback_token)
                        if room.channel is not None and room.channel.status is not None:
                            room.record_chat(room.channel.status)
                except BaseException:
                    with self._lock:
                        room.expired = True
                        self._wake()
                    room.retire()
                    raise

    def is_owner(self, workshop_id):
        try:
            return self._room(workshop_id).owner
        except WrongState:
            return False

    def _room(self, wid):
        self._expire()
        with self._lock:
            if not wid or wid not in self._rooms or self._rooms[wid].expired:
                raise WrongState
            return self._rooms[wid]

    @contextmanager
    def activity(self, workshop_id, *, log=None, poll=False):
        # Admission and expiry use the same lock. Never hold it during a request.
        with self._lock:
            room = self._room(workshop_id)
            if log is not None and room.log is not log:
                raise WrongState
            # A forgotten tab keeps polling. A poll is a sign of use only while the visitor
            # is waiting for this workshop to finish something.
            held = not poll or room.state in _WORKING
            room.active += held
        try:
            yield room
        finally:
            if held:
                with self._lock:
                    room.active -= 1
                    self._touch(room)

    def put_picture(self, workshop_id, png, *, photo_size=None):
        with self.activity(workshop_id) as room, room.changed:
            room.require("new")
            if photo_size is None and room.owner and room.model_passed is not False:
                raise WrongState
            if photo_size is not None:
                if not room.owner:
                    raise WrongState
                ready, reason = (
                    room.env.owner_ready() if room.model_passed is True else (False, "model_check")
                )
                if not ready:
                    refused = PhotoRefused(reason)
                    room.log.append("owner.photo_refused", {"reason": refused.reason})
                    raise refused
                if len(png) > self.origin.max_bytes:
                    raise PhotoTooLarge
            # CardJob and the approver both require an alphanumeric first character.
            asset = secrets.token_urlsafe(24)
            while not ASSET.fullmatch(asset):
                asset = secrets.token_urlsafe(24)
            if room.origin_id:
                # An earlier upload failed. Finish removing it before choosing a new ID,
                # so the cleanup record never stops naming a picture that may exist.
                _withdraw_origin(self.config.origin_root, room.origin_id)
                room.origin_id = ""
            digest = sha256(png).hexdigest()
            # Record the cleanup before the picture exists, so a crash at any later
            # point still leaves the restart enough to remove it.
            room.origin_id = asset
            try:
                room.save_teardown()
            except BaseException:
                room.origin_id = ""
                raise
            try:
                self.origin.put(asset, png)
            except BaseException:
                _withdraw_origin(self.config.origin_root, asset)
                raise
            room.digest = digest
            room.state = "picture"
            if photo_size is not None:
                width, height = photo_size
                room.log.append("owner.photo_accepted", {"width": width, "height": height})
            return asset

    def grant(self, workshop_id):
        with self.activity(workshop_id) as room:
            return self._grant(room)

    def _grant(self, room):
        with room.changed:
            room.require("picture")
            with closing(Ledger(room.path)) as ledger:
                greetings = room.env.greetings if room.boot_result is not None else {}
                for template in TEMPLATES:
                    clean = (
                        with_greeting(template, greetings.get(template))
                        if template in CARDS
                        else approved_recipe(template)
                    )
                    ledger.pin_recipe(template, room.digest, json.dumps(clean, sort_keys=True))
                ledger.grant(room.digest)
            room.state = "granting"
        try:
            room.worker.start()
        except Exception:
            with room.changed:
                room.state = "failed"
                room.changed.notify_all()
                room.try_close_chat()
            raise
        return {"granted": True}

    def wait_for_jobs(self, workshop_id, timeout):
        with self.activity(workshop_id) as room:
            room.worker.join(timeout)
            if room.worker.is_alive():
                raise TimeoutError("The helpers are still working.")

    def approve(self, workshop_id, request_id):
        with self.activity(workshop_id) as room:
            return room.approve(request_id)

    def take_back(self, workshop_id):
        with self.activity(workshop_id) as room:
            return room.take_back()

    def events(self, workshop_id):
        return self._room(workshop_id).log

    def card(self, workshop_id, card_id):
        with self.activity(workshop_id) as room, room.changed:
            if card_id not in room.released:
                raise UnknownCard
            return room.released[card_id]

    def receipt(self, workshop_id):
        with self.activity(workshop_id) as room, room.changed:
            receipt = dict(room.result, sender_name=room.sender, state=room.state)
            if room.telegram is not None:
                receipt["telegram"] = room.telegram.copy()
            return receipt

    def _open_count(self):
        return sum(bool(r.wid) and not r.expired for r in self._rooms.values())

    def status(self):
        self._expire()
        with self._lock:
            return {"workshops_open": self._open_count()}

    def numbers(self):
        self._expire()
        with self._lock:
            return {
                "workshops_open": self._open_count(),
                "cards_made": self._made + sum(r.made for r in self._rooms.values()),
                "takebacks_completed": self._completed
                + sum(r.completed for r in self._rooms.values()),
            }
