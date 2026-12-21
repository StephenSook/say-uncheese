"""Take a picture back from every helper that may hold it, in causal order (plan task LP14).

`TakeBack.run` is the only entry point. It holds the record lock for the whole take-back,
so no other caller can write between its steps.

1. Commit. `ledger.take_back` supersedes every pending version that used the picture and
   writes the withdrawn rule in the same transaction. The withdrawal guard reads that same
   ledger, so a re-grant is refused from this moment. Then the picture origin stops
   admitting new requests (open responses keep running). Nothing is deleted.
   The inputs are then fixed for the run: each helper's replacement policy is copied into
   the record folder, and that copy is what is pushed and fingerprinted. A retry must name
   every helper (id and sandbox) any earlier attempt of this withdrawal named.
2. Cut. All helpers get their replacement policies at the same time (`openshell policy set
   --wait`), because a sandbox asks for a new policy only every few seconds. Then each
   effective policy is read back. The readback must pass the gateway admission checks the
   guard makes, come from the sandbox's own policy, show the pushed version or newer, and
   grant none of the asset's withdrawn rules (every rule the ledger holds for this
   withdrawal, not only this call's). OpenShell, not our app, closes an open download.
3. to 5. The three facts per helper, each recorded as observed, whatever it shows: the cut,
   the denied refetch with the refused re-grant, and the rebuild. A re-grant result counts
   only while the guard is alive; otherwise it is `could_not_check`. A confirming fact
   with no evidence is recorded as unsupported and does not count toward `complete`.
6. Quarantine (`services/broker/settle.py`). Each helper with a clean readback stays
   alive with no grant until no guarded write is in flight, no draft is pending and two
   readbacks agree. A late grant leads to another push. That load voids the helper's
   earlier facts. After settlement, repeat steps 3 to 5 for each such helper. A helper
   that cannot settle holds the deletion and the run ends `incomplete`.
7. Delete. Origin bytes are purged only after every helper, since its latest load in this
   attempt, had a clean readback and confirmed facts, and only while the ledger's writer
   slot is held and it still holds exactly the rules this run checked: a restore (or a new rule)
   cannot land between that check and the deletion. A restore since the commit ends the
   run as `superseded`, with nothing deleted; a rule added mid-run ends it `incomplete`.
   Record `picture.purging` before deletion and `picture.purged` after it. If only the
   intent survived, a retry repeats all checks and calls the idempotent purge again.
   Sandboxes go at workshop end, under the same rule.

Every helper (id and sandbox) an attempt names is also kept in a bindings file per
withdrawal, replaced atomically before the attempt starts, so a torn or unreadable record
line can never shrink the set a retry must cover.

Every step appends one event to `events.jsonl`, naming its workshop, asset and withdrawal
revision. The record can only save work, never stand in for the live state: a repeat is
`already_taken_back` only when the latest attempt ended in a complete receipt for these
inputs with nothing after it, and a live readback of every helper, now, grants none of the
withdrawn rules. Otherwise the steps run again.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from services.guard import matching
from services.guard.gen import sandbox_pb2 as sb
from services.guard.ledger_adapter import Rule

FACT_EVENTS = {
    # none_open: nothing was downloading when the picture was taken back, so there was
    # nothing for OpenShell to cut. It counts only when its counters are saved as evidence.
    "cut": {
        "cut": "download.cut",
        "none_open": "download.none_open",
        "not_cut": "download.not_cut",
    },
    "fetch": {
        "denied": "fetch.denied",
        "not_denied": "fetch.not_denied",
        "could_not_check": "fetch.could_not_check",
    },
    "regrant": {
        "refused": "regrant.refused",
        "allowed": "regrant.allowed",
        "could_not_check": "regrant.could_not_check",
    },
    # none_unsent: every card that used the picture had already gone out, so nothing was
    # left to rebuild. It counts only when the sent cards are saved as evidence.
    "rebuild": {
        "rebuilt": "card.rebuilt",
        "replacement_verified": "card.replacement_verified",
        "none_unsent": "card.none_unsent",
        "not_rebuilt": "card.not_rebuilt",
    },
}
_KIND_OF = {name: kind for kind, names in FACT_EVENTS.items() for name in names.values()}
FACT_NAMES = set(_KIND_OF)
CONFIRMED = {
    "download.cut",
    "download.none_open",
    "fetch.denied",
    "regrant.refused",
    "card.rebuilt",
    "card.replacement_verified",
    "card.none_unsent",
}
FACT_KINDS = {"download", "fetch", "regrant", "card"}
STARTS = ("takeback.committed", "takeback.resumed")
DELETIONS = ("picture.purged", "sandbox.destroyed")
QUARANTINE = {
    "quarantine.settled",
    "quarantine.could_not_settle",
    "quarantine.draft_rejected",
    "quarantine.write_in_flight",
    "quarantine.late_grant_found",
    "quarantine.repushed",
    "quarantine.readback_unusable",
}
# Quarantine events that mean the helper is not settled (any more).
UNSETTLING = {"quarantine.could_not_settle", "quarantine.late_grant_found"}
LOADS = {"policy.loaded", "quarantine.repushed"}
READBACKS = {
    "policy.clean",
    "policy.readback_unusable",
    "policy.readback_stale",
    "policy.still_grants",
}
KNOWN_EVENTS = {
    *STARTS,
    *DELETIONS,
    "picture.purging",
    *FACT_NAMES,
    *READBACKS,
    *QUARANTINE,
    "origin.closed_to_new_requests",
    "record.unreadable_lines",
    "policy.loaded",
    "policy.copy_restored",
    "takeback.interrupted",
    "takeback.repeat",
    "receipt.ready",
    "takeback.superseded",
    "takeback.rules_changed",
}
# Fields every event row owns. Callers cannot set them; observation evidence is nested.
RESERVED = frozenset({"event", "workshop", "asset", "revision", "time"})
WHOLE_POLICY = "(whole policy)"
LOADED_LINE = re.compile(r"(?:\u2713\s+)?Policy version (\d+) loaded \(active version: (\d+)\)")
ACTIVE_WAIT = 5.0  # seconds to wait for the gateway's second write after "loaded"
EVIDENCE_LIMIT = 16 * 1024  # bytes of JSON per observation; larger evidence is summarised
LOCK_TIMEOUT = 120.0


class PolicyChanged(RuntimeError):
    """Our saved copy of a helper's policy changed after it was fingerprinted."""


class OrderError(RuntimeError):
    """A step would run before the steps it depends on."""


@dataclass(frozen=True)
class HelperBinding:
    helper_id: str
    sandbox: str
    replacement_policy: Path  # the helper's policy with no picture grant


@dataclass(frozen=True)
class Observation:
    status: str
    evidence: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Readback:
    version: int
    policy: Any
    problem: str | None = None  # set when the gateway's own config fields refuse it


class Policies(Protocol):
    # What OpenShell said it was sent, for each sandbox: the version and the start of its hash.
    submitted: dict[str, tuple[int, str]]
    # Sandboxes whose last push kept the policy they already had (no new load).
    unchanged: set[str]

    def push(self, sandbox: str, policy_path: Path, *, timeout: float = 120.0) -> int: ...
    def effective(self, sandbox: str, *, timeout: float = 20.0) -> Readback: ...


class Picture(Protocol):
    def takeback(self, asset_id: str) -> None: ...
    def purge(self, asset_id: str, *, timeout: float) -> None:
        """Delete idempotently within timeout or raise TimeoutError before deletion."""
        ...


class Quarantine(Protocol):
    def settle(
        self,
        sandbox: str,
        policy_path: Path,
        rules: list[dict],
        record: Callable[..., Any],
        floor: int = 0,
    ) -> str: ...

    def final_check(
        self, sandbox: str, rules: list[dict], floor: int = 0, *, timeout: float = 30.0
    ) -> str | None: ...


class Facts(Protocol):
    def before_push(self, helper: HelperBinding) -> None:
        """Read what must be read after the origin closed to new requests and before the
        policy push: the origin's counters for this helper, so the cut can be told apart
        from a download that had already ended."""

    def cut(self, helper: HelperBinding) -> Observation: ...
    def denial(self, helper: HelperBinding) -> tuple[Observation, Observation]: ...
    def rebuild(self, helper: HelperBinding) -> Observation: ...


@dataclass
class Report:
    asset_id: str
    changed: bool
    status: str  # complete, incomplete, superseded, already_taken_back
    revision: int
    superseded: list[int]
    replacements: list[int]
    events: list[dict]


def _digest(*parts: bytes) -> str:
    h = hashlib.sha256(b"say-uncheese/takeback/v1")
    for part in parts:
        h.update(len(part).to_bytes(8, "big"))
        h.update(part)
    return h.hexdigest()


def _write_private(target: Path, data: bytes) -> None:
    """Replace `target` atomically with `data`, readable only by this user."""
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)


def binding_print(helper: HelperBinding) -> str:
    """Fingerprint of a helper as this attempt will treat it: id, sandbox, policy bytes."""
    policy = Path(helper.replacement_policy).read_bytes()
    return _digest(helper.helper_id.encode(), helper.sandbox.encode(), policy)


def inputs_print(origin_id: str, rules: list[dict]) -> str:
    """Fingerprint of the take-back's own inputs: the origin id and every withdrawn rule."""
    canonical = sorted(
        json.dumps(r, sort_keys=True, separators=(",", ":"), default=str) for r in rules
    )
    return _digest(origin_id.encode(), *(r.encode() for r in canonical))


def _current_attempt(events: list[dict]) -> list[dict]:
    """Events from the last start event on; empty if the record has none."""
    for i in range(len(events) - 1, -1, -1):
        if events[i].get("event") in STARTS:
            return events[i:]
    return []


def _helper_state(events: list[dict]) -> tuple[dict[str, set[str]], set[str], set[str]]:
    """Per helper: the fact kinds recorded since its latest load, and whether its latest
    readback was clean."""
    loaded: set[str] = set()
    kinds: dict[str, set[str]] = {}
    latest: dict[str, str] = {}
    settled: set[str] = set()
    for e in events:
        helper, name = e.get("helper"), e.get("event")
        if helper is None:
            continue
        if name in LOADS:
            # A new load starts the helper over: earlier readbacks and facts described
            # the policy it replaced.
            loaded.add(helper)
            latest.pop(helper, None)
            kinds[helper] = set()
            settled.discard(helper)
        elif name == "quarantine.settled" and helper in loaded:
            settled.add(helper)
        elif name in UNSETTLING:
            settled.discard(helper)
        elif name in READBACKS and helper in loaded:
            latest[helper] = name
        elif name in FACT_NAMES and helper in loaded:
            kinds.setdefault(helper, set()).add(name.split(".")[0])
    clean = {h for h, name in latest.items() if name == "policy.clean"}
    return kinds, clean, settled


def current_facts(events: list[dict], helper_ids: list[str]) -> list[dict]:
    """Return the last look of each kind after each helper's last load, if it is supported."""
    attempt = _current_attempt(events)
    kinds, _, _ = _helper_state(attempt)
    loaded = kinds.keys() & set(helper_ids)
    seen = set()
    rows = []
    for row in reversed(attempt):
        helper, name = row.get("helper"), row.get("event")
        if helper not in loaded:
            continue
        if name in LOADS:
            loaded.remove(helper)
        elif name in FACT_NAMES and (_KIND_OF[name], helper) not in seen:
            seen.add((_KIND_OF[name], helper))
            if not row.get("unsupported"):
                rows.append(row)
    return rows[::-1]


def current_progress(events: list[dict]) -> list[dict]:
    """Keep the current attempt's commit and one load notice per helper."""
    notices = {}
    for row in _current_attempt(events):
        name = row.get("event")
        if name in ("takeback.committed", "policy.loaded") and not row.get("unsupported"):
            notices[name, row.get("helper")] = row
    return list(notices.values())


def order_problems(attempt: list[dict], helper_ids: list[str], *, finished: bool) -> list[str]:
    """Problems with the causal order of one attempt's events; empty means it held.

    `finished` also requires the attempt to end with its receipt. A deletion needs every
    helper to have had, earlier in the same attempt, a clean readback after its load and
    all of its facts.
    """
    names = [e.get("event") for e in attempt]
    problems: list[str] = []
    for name in sorted({n for n in names if n not in KNOWN_EVENTS}, key=str):
        problems.append(f"unknown event {name!r}")
    if not names or names[0] not in STARTS:
        problems.append("takeback.committed (or takeback.resumed) must come first")
    if any(n in STARTS for n in names[1:]):
        problems.append("one attempt holds a single start event")
    if finished and (not names or names[-1] != "receipt.ready"):
        problems.append("receipt.ready must come last")
    if (
        finished
        and names
        and names[-1] == "receipt.ready"
        and attempt[-1].get("status") == "complete"
        and "picture.purged" not in names
    ):
        problems.append("a complete receipt needs picture.purged before it")
    loaded: set[str] = set()
    for e in attempt:
        helper, name = e.get("helper"), e.get("event")
        if helper is None:
            continue
        if name in LOADS:
            loaded.add(helper)
        elif (name in FACT_NAMES or name in READBACKS) and helper not in loaded:
            problems.append(f"{name} for {helper} came before its policy.loaded")
    kinds, _, _ = _helper_state(attempt)
    for helper in helper_ids:
        if kinds.get(helper, set()) != FACT_KINDS:
            problems.append(f"{helper} is missing a fact: has {sorted(kinds.get(helper, set()))}")
    intent = None
    for i, name in enumerate(names):
        if name == "picture.purging":
            intent = attempt[i]
        if name == "picture.purged":
            if intent is None or intent.get("origin_id") != attempt[i].get("origin_id"):
                problems.append("picture.purged needs picture.purging first")
            intent = None
        if name in DELETIONS:
            kinds_before, clean_before, settled_before = _helper_state(attempt[:i])
            if any(kinds_before.get(h, set()) != FACT_KINDS for h in helper_ids):
                problems.append(f"{name} came before every helper's three facts")
            if any(h not in clean_before for h in helper_ids):
                problems.append(f"{name} came before every helper's clean readback")
            if any(h not in settled_before for h in helper_ids):
                problems.append(f"{name} came before every helper's quarantine settled")
    return problems


def check_order(events: list[dict], helper_ids: list[str]) -> list[str]:
    """Order problems in the latest attempt of a finished take-back record."""
    return order_problems(_current_attempt(events), helper_ids, finished=True)


def _stored(evidence: Any) -> tuple[dict, bool]:
    """Observation evidence as plain JSON (or a summary), and whether it backs a claim.

    Evidence backs a claim when it is a non-empty mapping that can be stored; a summary of
    a large one keeps its hash, so it still does.
    """
    try:
        text = json.dumps(evidence, default=str, sort_keys=True)
    except (TypeError, ValueError, RecursionError):
        return {"unserializable": type(evidence).__name__}, False
    backed = isinstance(evidence, dict) and bool(evidence)
    if len(text) > EVIDENCE_LIMIT:
        return {"too_large": len(text), "sha256": hashlib.sha256(text.encode()).hexdigest()}, backed
    return json.loads(text), backed


def _bounded(evidence: Any) -> dict:
    return _stored(evidence)[0]


def _grants(policy, rules: list[dict]) -> list[str]:
    """Policy rules that would still allow any of the withdrawn requests."""
    return sorted({name for rule in rules for name in still_granted(policy, rule)})


def readback_problem(config, workspace: str) -> str | None:
    """Why a GetSandboxConfig answer cannot prove the helper's policy, or None.

    Mirrors the admission checks the guard makes (services/guard/matching.py
    lifecycle_endpoints), and is stricter in one way: the policy must come from the
    sandbox itself, because a gateway-global policy is not the one this take-back pushed.
    """
    if not workspace:
        return "no workspace"
    if config.configuration_error:
        return "configuration error"
    if not config.configuration_admitted:
        return "configuration not admitted"
    if config.workspace and config.workspace != workspace:
        return "another workspace"
    if not config.HasField("policy"):
        return "no policy"
    if config.global_policy_version or config.policy_source != sb.POLICY_SOURCE_SANDBOX:
        return "not the sandbox's own policy"
    return None


@dataclass(frozen=True)
class _Bound:
    """A helper as this run fixed it: its policy is the record's own copy."""

    helper_id: str
    sandbox: str
    policy: Path
    print: str
    data: bytes = field(default=b"", repr=False)  # the bytes `print` names

    @property
    def binding(self) -> HelperBinding:
        return HelperBinding(self.helper_id, self.sandbox, self.policy)


@dataclass
class TakeBack:
    workshop_id: str
    ledger: Any
    picture: Picture
    policies: Policies
    facts: Facts
    guard_alive: Callable[[], bool]
    evidence: Path
    quarantine: Quarantine
    lock_timeout: float = LOCK_TIMEOUT
    final_deadline: float = 30.0
    on_event: Callable[[dict], None] | None = None  # hears each event once it is saved

    def __post_init__(self) -> None:
        if not self.workshop_id:
            raise ValueError("Give the take-back the workshop id its record belongs to.")
        self.evidence = Path(self.evidence)
        self.events: list[dict] = []
        self.positions: list[int] = []  # record line of each loaded event
        self.bad: list[int] = []  # record lines that could not be read
        self.attempt_start = 0
        self.asset: str | None = None
        self.revision: int | None = None
        self.clean_versions: dict[str, int] = {}  # helper -> version its readback proved
        self.settled_versions: dict[str, int] = {}  # helper -> version it settled at

    # -- the event record ---------------------------------------------------------
    def _event(self, name: str, **fields) -> dict:
        clash = RESERVED & fields.keys()
        if clash:
            raise ValueError(f"event fields {sorted(clash)} are reserved")
        row = {
            "event": name,
            "workshop": self.workshop_id,
            "asset": self.asset,
            "revision": self.revision,
            "time": datetime.now(UTC).isoformat(),
            **fields,
        }
        line = json.dumps(row, default=str) + "\n"
        self.evidence.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = self.evidence / "events.jsonl"
        with path.open("a+b") as f:
            # A crash can leave a torn last line. Start ours on a fresh line so the
            # fragment never swallows it.
            if f.tell() and (f.seek(-1, os.SEEK_END), f.read(1))[1] != b"\n":
                line = "\n" + line
            f.write(line.encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
        self.events.append(row)
        if self.on_event:
            # A listener only shows progress. It cannot change or stop a take-back.
            with suppress(Exception):
                self.on_event(json.loads(line))
        return row

    def _fact(self, kind: str, helper: _Bound, obs: Observation) -> tuple[str, bool]:
        names = FACT_EVENTS[kind]
        if not isinstance(obs, Observation) or obs.status not in names:
            raise ValueError(f"unknown {kind} observation: {getattr(obs, 'status', obs)!r}")
        name = names[obs.status]
        evidence, backed = _stored(obs.evidence)
        extra = {"unsupported": True} if name in CONFIRMED and not backed else {}
        self._event(name, helper=helper.helper_id, evidence=evidence, **extra)
        return name, backed

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """One take-back at a time per record, across processes on this host."""
        self.evidence.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.evidence, 0o700)
        with (self.evidence / ".lock").open("a") as lock:
            deadline = time.monotonic() + self.lock_timeout
            while True:
                try:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() > deadline:
                        raise TimeoutError("another take-back holds this record") from None
                    time.sleep(0.05)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    # -- inputs ------------------------------------------------------------------
    @staticmethod
    def _check_helpers(helpers: list[HelperBinding]) -> list[str]:
        ids = [h.helper_id for h in helpers]
        if not ids:
            raise ValueError("Give every helper that may hold the grant.")
        if len(set(ids)) != len(ids):
            raise ValueError("Give each helper once.")
        sandboxes = [h.sandbox for h in helpers]
        if len(set(sandboxes)) != len(sandboxes):
            raise ValueError("Give each helper its own sandbox.")
        return ids

    def _keep_policy(self, source: Path) -> tuple[Path, bytes]:
        """A private copy of a replacement policy, named by its content."""
        data = Path(source).read_bytes()
        folder = self.evidence / "policies" / hashlib.sha256(data).hexdigest()
        name = Path(source).name
        target = folder / (name if name not in ("", ".", "..") else "policy.yaml")
        if not target.is_file() or target.read_bytes() != data:
            _write_private(target, data)
        return target, data

    def _restore_copy(self, helper: _Bound) -> None:
        """Put back the bytes the receipt names before anything can push the copy again.
        A facts call between the push and quarantine sees the copy's path and could edit it."""
        try:
            same = helper.policy.read_bytes() == helper.data
        except FileNotFoundError:
            same = False
        if not same:
            _write_private(helper.policy, helper.data)
            self._event("policy.copy_restored", helper=helper.helper_id)

    def _snapshot(self, helpers: list[HelperBinding]) -> tuple[_Bound, ...]:
        """Fix the helpers for this run, so a caller changing its list or a policy file
        mid-run cannot change what is pushed, checked or written in the receipt."""
        bound = []
        for h in helpers:
            policy, data = self._keep_policy(h.replacement_policy)
            print_ = _digest(h.helper_id.encode(), h.sandbox.encode(), data)
            bound.append(_Bound(h.helper_id, h.sandbox, policy, print_, data))
        return tuple(bound)

    def _withdrawn(self) -> list[dict]:
        """Every rule the ledger holds for this withdrawal; empty once it was restored."""
        keep = ("host", "port", "method", "path", "binary")
        rows = [
            {k: r[k] for k in keep}
            for r in self.ledger.list_withdrawn()
            if r["asset_id"] == self.asset and r["withdrawal_revision"] == self.revision
        ]
        return sorted(rows, key=lambda r: json.dumps(r, sort_keys=True, default=str))

    # -- the saved record ---------------------------------------------------------
    def _saved(self, revision: int) -> tuple[list[dict], list[int], list[int]]:
        """This withdrawal's saved events with their record lines, and the unreadable lines.

        An unreadable line is skipped, but its position is kept: a complete receipt with an
        unreadable line after it does not finish a retry.
        """
        path = self.evidence / "events.jsonl"
        if not path.exists():
            return [], [], []
        rows, positions, bad = [], [], []
        for i, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines()):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                bad.append(i)
                continue
            if not isinstance(row, dict):
                bad.append(i)
                continue
            if (row.get("workshop"), row.get("asset"), row.get("revision")) == (
                self.workshop_id,
                self.asset,
                revision,
            ):
                rows.append(row)
                positions.append(i)
        return rows, positions, bad

    def _bindings_file(self) -> Path:
        key = _digest(
            self.workshop_id.encode(), str(self.asset).encode(), str(self.revision).encode()
        )
        return self.evidence / "bindings" / f"{key[:32]}.json"

    def _kept_bindings(self) -> set[tuple[str, str]]:
        """The helpers every earlier attempt of this withdrawal named, from the bindings
        file. A file that exists but cannot be read stops the run: it may hide a helper."""
        path = self._bindings_file()
        if not path.exists():
            return set()
        try:
            kept = json.loads(path.read_text(encoding="utf-8"))
            pairs = {(str(h), str(s)) for h, s in kept["bindings"]}
        except (ValueError, KeyError, TypeError, RecursionError):
            raise ValueError(
                f"The bindings record {path.name} cannot be read. Check it before retrying."
            ) from None
        return pairs

    def _keep_bindings(self, pairs: set[tuple[str, str]]) -> None:
        path = self._bindings_file()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        body = {
            "workshop": self.workshop_id,
            "asset": self.asset,
            "revision": self.revision,
            "bindings": sorted([h, s] for h, s in pairs),
        }
        fd, temporary = tempfile.mkstemp(dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(body, f)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def _required(self, binds: tuple[_Bound, ...]) -> None:
        """A retry names every helper an earlier attempt of this withdrawal named, then the
        bindings file grows to hold this run's helpers too."""
        named = self._kept_bindings()
        for e in self.events:
            if e.get("event") in STARTS and isinstance(e.get("bindings"), dict):
                named |= {(str(k), str(v)) for k, v in e["bindings"].items()}
        now = {(b.helper_id, b.sandbox) for b in binds}
        missing = named - now
        if missing:
            listed = ", ".join(f"{h} in {s}" for h, s in sorted(missing))
            raise ValueError(f"This take-back already covers {listed}. Give every one again.")
        self._keep_bindings(named | now)

    def _finished(self, binds: tuple[_Bound, ...], inputs: str) -> bool:
        """True only if the latest attempt ended in a complete receipt for these inputs,
        with nothing after it but repeats, and no unreadable line after it."""
        names = [e.get("event") for e in self.events]
        receipts = [i for i, n in enumerate(names) if n == "receipt.ready"]
        if not receipts:
            return False
        last = receipts[-1]
        if any(n != "takeback.repeat" for n in names[last + 1 :]):
            return False
        if not any(n in STARTS for n in names[:last]):
            return False
        if any(line > self.positions[last] for line in self.bad):
            return False
        receipt = self.events[last]
        start = max(i for i, n in enumerate(names[:last]) if n in STARTS)
        helper_ids = [b.helper_id for b in binds]
        if order_problems(self.events[start : last + 1], helper_ids, finished=True):
            return False
        return (
            receipt.get("status") == "complete"
            and receipt.get("inputs") == inputs
            and receipt.get("helpers") == {b.helper_id: b.print for b in binds}
        )

    def _live_clean(self, binds: tuple[_Bound, ...], rules: list[dict]) -> str | None:
        """None when every helper's live policy, read now, grants none of the rules;
        otherwise why not."""
        verified: dict[str, int] = {}
        for event in _current_attempt(self.events):
            if event.get("event") in ("policy.clean", "quarantine.settled"):
                helper = event.get("helper")
                version = event.get("version")
                if type(version) is not int or version < 0:
                    return f"{helper}: missing verified version"
                verified[helper] = max(verified.get(helper, 0), version)
        for b in binds:
            if b.helper_id not in verified:
                return f"{b.helper_id}: missing verified version"
            try:
                got = self.policies.effective(b.sandbox)
            except Exception as exc:  # noqa: BLE001 - an unreadable helper is not clean
                return f"{b.helper_id}: live readback failed ({type(exc).__name__})"
            if got.problem:
                return f"{b.helper_id}: {got.problem}"
            if got.version < verified[b.helper_id]:
                return f"{b.helper_id}: live policy older than the newest verified version"
            if _grants(got.policy, rules):
                return f"{b.helper_id}: live policy still grants the picture"
        return None

    # -- steps -------------------------------------------------------------------
    def _commit(self, asset_id: str, origin_id: str, rule: dict):
        before = self.ledger.revision
        result = self.ledger.take_back(asset_id, rule=rule)
        # A repeat returns the earlier withdrawal's revision, which is never above `before`.
        fresh = result.revision > before
        self.asset, self.revision = asset_id, result.revision
        # Close the origin before reading or writing the record, so an unreadable or
        # unwritable record never leaves the picture served. Idempotent at the origin.
        self.picture.takeback(origin_id)
        # Always read the record: two callers can both see a revision change, so `fresh`
        # only names the start event and never skips the record.
        self.events, self.positions, self.bad = self._saved(result.revision)
        return result, fresh

    def _cut(self, helper: _Bound, rules: list[dict], version: int) -> bool:
        # Save what was sent, so a reader can compare it with the hash that OpenShell loaded.
        sent = self.policies.submitted.get(helper.sandbox)
        named = {"submitted": list(sent)} if sent else {}
        if helper.sandbox in self.policies.unchanged:
            # OpenShell kept the policy in force. Say so, so no reader waits for a new load.
            named["unchanged"] = True
        self._event("policy.loaded", helper=helper.helper_id, version=version, **named)
        got = self.policies.effective(helper.sandbox)
        if got.problem:
            self._event("policy.readback_unusable", helper=helper.helper_id, reason=got.problem)
            return False
        if got.version < version:
            self._event(
                "policy.readback_stale", helper=helper.helper_id, pushed=version, read=got.version
            )
            return False
        left = _grants(got.policy, rules)
        if left:
            self._event("policy.still_grants", helper=helper.helper_id, rules=left)
            return False
        self._event("policy.clean", helper=helper.helper_id, version=got.version)
        self.clean_versions[helper.helper_id] = got.version
        return True

    def _gather(self, helper: _Bound) -> list[tuple[str, bool]]:
        binding = helper.binding
        got = [self._fact("cut", helper, self.facts.cut(binding))]
        fetch, regrant = self.facts.denial(binding)
        got.append(self._fact("fetch", helper, fetch))
        try:
            alive = bool(self.guard_alive())
        except Exception:  # noqa: BLE001 - an unreachable guard is a result, not a crash
            alive = False
        if not alive:
            regrant = Observation("could_not_check", {"reason": "guard not answering"})
        got.append(self._fact("regrant", helper, regrant))
        got.append(self._fact("rebuild", helper, self.facts.rebuild(binding)))
        return got

    def _rules_now(self, rules: list[dict]) -> str:
        """ "same", "restored" (the ledger holds no rule for this withdrawal) or "changed"."""
        now = self._withdrawn()
        if not now:
            return "restored"
        return "same" if now == rules else "changed"

    def _quarantine(self, helper: _Bound, rules: list[dict]) -> bool:
        def record(name: str, **fields) -> None:
            if name not in QUARANTINE:
                raise ValueError(f"unknown quarantine event {name!r}")
            event = self._event(name, helper=helper.helper_id, **fields)
            if name == "quarantine.settled" and isinstance(event.get("version"), int):
                self.settled_versions[helper.helper_id] = event["version"]

        floor = self.clean_versions.get(helper.helper_id, 0)
        self._restore_copy(helper)  # settle may repush this copy
        got = self.quarantine.settle(helper.sandbox, helper.policy, rules, record, floor=floor)
        return got == "settled"

    def _purge(self, origin_id: str, binds: tuple[_Bound, ...], rules: list[dict]) -> str:
        """Delete the origin bytes if this attempt's order allows it, while holding the
        ledger's writer slot, and only while the ledger holds exactly `rules` for this withdrawal.
        Returns "purged", "not_settled", "restored" or "changed"."""
        attempt = [
            *self.events[self.attempt_start :],
            {"event": "picture.purging", "origin_id": origin_id},
            {"event": "picture.purged", "origin_id": origin_id},
        ]
        problems = order_problems(attempt, [b.helper_id for b in binds], finished=False)
        if problems:
            raise OrderError("; ".join(problems))
        unsettled: list[tuple[str | None, str]] = []
        with self.ledger.holding_writes():
            end = time.monotonic() + self.final_deadline
            state = self._rules_now(rules)
            if state != "same":
                return state
            # No grant, take-back or restore can land while the slot is held, and the
            # guard cannot decide a write either, so these readbacks hold until the purge.
            for b in binds:
                floor = self.settled_versions.get(b.helper_id, 0)
                remaining = end - time.monotonic()
                if remaining <= 0:
                    unsettled.append((b.helper_id, "out of time"))
                    break
                reason = self.quarantine.final_check(
                    b.sandbox, rules, floor=floor, timeout=remaining
                )
                if time.monotonic() >= end:
                    reason = "out of time"
                if reason:
                    unsettled.append((b.helper_id, reason))
                    if reason == "out of time":
                        break
            if not unsettled:
                self._event("picture.purging", origin_id=origin_id)
                remaining = end - time.monotonic()
                try:
                    if remaining <= 0:
                        raise TimeoutError
                    self.picture.purge(origin_id, timeout=remaining)
                except TimeoutError:
                    unsettled.append((None, "out of time"))
                else:
                    self._event("picture.purged", origin_id=origin_id)
                    return "purged"
        for helper_id, reason in unsettled:
            self._event(
                "quarantine.could_not_settle",
                helper=helper_id,
                reason=reason if reason == "out of time" else f"before the purge: {reason}",
            )
        return "not_settled"

    def _steps(self, origin_id: str, binds: tuple[_Bound, ...], rules: list[dict]):
        if not rules:
            self._event("takeback.superseded")
            return "superseded", []
        for b in binds:
            self.facts.before_push(b.binding)
        # The hook saw our saved copy. What is pushed must be what the receipt names.
        for b in binds:
            if binding_print(b.binding) != b.print:
                raise PolicyChanged(f"{b.helper_id}: saved policy changed before the push")
        # A helper that waits for another one could finish its download in that time.
        with ThreadPoolExecutor(max_workers=max(1, len(binds))) as pool:
            pushes = [pool.submit(self.policies.push, b.sandbox, b.policy) for b in binds]
        done = [(b, p) for b, p in zip(binds, pushes, strict=True) if not p.exception()]
        errors = [error for p in pushes if (error := p.exception())]
        clean = []
        for b, p in done:
            try:
                clean.append(self._cut(b, rules, p.result()))
            except Exception as error:  # noqa: BLE001 - raised below, after the proof is saved
                errors.append(error)
        if errors:
            # The next try finds these downloads closed. Save now what closed them.
            for b, _ in done:
                self._fact("cut", b, self.facts.cut(b.binding))
            raise errors[0]
        observations = {b.helper_id: self._gather(b) for b in binds}
        self.settled_versions.clear()
        # Only helpers with a clean readback are held; an unclean one already stops the run.
        settled = all(clean) and all([self._quarantine(b, rules) for b in binds])
        repushed = {
            e["helper"]
            for e in self.events[self.attempt_start :]
            if e["event"] == "quarantine.repushed"
        }
        for b in binds:
            if b.helper_id in repushed:
                # Settlement verified two clean reads after this helper's last push.
                version = self.settled_versions.get(b.helper_id)
                if version is not None:
                    self._event("policy.clean", helper=b.helper_id, version=version)
                observations[b.helper_id] = self._gather(b)
        facts = [fact for group in observations.values() for fact in group]
        names = [n if backed or n not in CONFIRMED else f"{n} (no evidence)" for n, backed in facts]
        confirmed = all(n in CONFIRMED and backed for n, backed in facts)
        outcome = self._purge(origin_id, binds, rules) if settled and confirmed else "not_settled"
        after = self._rules_now(rules)
        if "restored" in (outcome, after):
            self._event("takeback.superseded")
            return "superseded", names
        if "changed" in (outcome, after):
            self._event("takeback.rules_changed")
            return "incomplete", names
        return ("complete" if outcome == "purged" else "incomplete"), names

    # -- the whole take-back -----------------------------------------------------------
    def run(
        self,
        asset_id: str,
        origin_id: str,
        rule: dict,
        helpers: list[HelperBinding],
        *,
        prepare_policy: Callable[[], None] | None = None,
    ) -> Report:
        helpers = list(helpers)  # read once: a one-shot iterable or a later change has no say
        ids = self._check_helpers(helpers)
        with self._locked():
            result, fresh = self._commit(asset_id, origin_id, rule)
            # Build from the committed ledger under the same lock as the snapshot.
            if prepare_policy is not None:
                prepare_policy()
            binds = self._snapshot(helpers)
            self._required(binds)
            rules = self._withdrawn()
            inputs = inputs_print(origin_id, rules)
            reason = None
            if rules and self._finished(binds, inputs):
                reason = self._live_clean(binds, rules)
                if reason is None:
                    row = self._event("takeback.repeat", helpers=sorted(ids), live="clean")
                    return Report(
                        asset_id, False, "already_taken_back", result.revision, [], [], [row]
                    )
            self.attempt_start = len(self.events)
            self._event(
                "takeback.committed" if fresh else "takeback.resumed",
                inputs=inputs,
                bindings={b.helper_id: b.sandbox for b in binds},
                superseded=result.superseded,
                replacements=result.replacements,
                **({"reason": reason} if reason else {}),
            )
            if self.bad:
                self._event("record.unreadable_lines", count=len(self.bad))
            self._event("origin.closed_to_new_requests", origin_id=origin_id)
            try:
                status, facts = self._steps(origin_id, binds, rules)
            except Exception as exc:
                self._event("takeback.interrupted", error=type(exc).__name__)
                raise
            self._event(
                "receipt.ready",
                status=status,
                inputs=inputs,
                helpers={b.helper_id: b.print for b in binds},
                facts=facts,
            )
            return Report(
                asset_id,
                True,
                status,
                result.revision,
                result.superseded,
                result.replacements,
                self.events,
            )


def still_granted(policy, rule: dict) -> list[str]:
    """Names of policy rules that would still allow the withdrawn request.

    Uses the guard's own validators. Anything they cannot inspect counts as still
    allowing the request: a policy-level feature (Cedar, middleware, credential rules,
    endpoint settings) gives WHOLE_POLICY, and a rule with no endpoints or an endpoint
    the matcher refuses gives that rule's name. The readback has to prove the picture is
    gone, not fail to find it.
    """
    withdrawn = Rule(rule["host"], int(rule["port"]), rule["method"], rule["path"])
    shell = sb.SandboxPolicy()
    shell.CopyFrom(policy)
    shell.ClearField("network_policies")
    names = []
    try:
        list(matching.policy_endpoints(shell))
    except matching.CannotInspect:
        names.append(WHOLE_POLICY)
    for name, entry in policy.network_policies.items():
        try:
            hit = any(matching.matches(ep, withdrawn) for ep, _ in matching.rule_endpoints(entry))
        except matching.CannotInspect:
            hit = True
        if hit:
            names.append(name)
    return sorted(names)


SUBMITTED_LINE = re.compile(
    r"(?:\u2713\s+)?Policy version (\d+) submitted \(hash: ([0-9a-f]{8,64})\)"
)
# The sandbox already holds this exact policy. OpenShell 0.1.12 exits 0 and does not wait.
UNCHANGED_LINE = re.compile(
    r"(?:\u00b7\s+)?Policy unchanged \(version (\d+), hash: ([0-9a-f]{8,64})\)"
)


class GatewayPolicies:
    """Push and read back helper policies through a running gateway."""

    def __init__(self, gateway, workspace: str = "default"):
        self.gateway = gateway
        self.workspace = workspace
        self.submitted: dict[str, tuple[int, str]] = {}
        # Sandboxes whose last push was answered "unchanged": no new load follows it.
        self.unchanged: set[str] = set()

    def push(self, sandbox: str, policy_path: Path, *, timeout: float = 120.0) -> int:
        self.submitted.pop(sandbox, None)
        self.unchanged.discard(sandbox)
        end = time.monotonic() + timeout
        out = self.gateway.run(
            "policy", "set", sandbox, "--policy", str(policy_path), "--yes", "--wait",
            timeout=min(timeout, 120.0),
        )  # fmt: skip
        # OpenShell 0.1.12 prints its confirmation on stderr (OS04 live run, 2026-12-18).
        # Only a whole line of one stream counts, so an error message that quotes the
        # phrase (or a phrase split across stdout and stderr) is never a confirmation.
        lines = [
            line.strip()
            for stream in (out.stdout, out.stderr)
            for line in (stream or "").splitlines()
        ]
        submitted = {(int(m[1]), m[2]) for line in lines if (m := SUBMITTED_LINE.fullmatch(line))}
        loads = {(int(m[1]), int(m[2])) for line in lines if (m := LOADED_LINE.fullmatch(line))}
        unchanged = [(int(m[1]), m[2]) for line in lines if (m := UNCHANGED_LINE.fullmatch(line))]
        if unchanged:
            # A take-back before any helper was allowed the picture pushes the policy the
            # sandbox already has. Accept exactly one such line and no other answer, and still
            # ask the gateway until that version is the active one. The caller then reads
            # the policy back and checks that no grant is left. No load follows, so the
            # evidence reads the policy already in force (services/evidence/facts.py).
            if out.returncode == 0 and len(unchanged) == 1 and not loads and not submitted:
                pair = unchanged[0]
                # The kept policy must be the active one itself, never an older one.
                if self._active(sandbox, pair[0], end, exact=True):
                    self.submitted[sandbox] = pair
                    self.unchanged.add(sandbox)
                    return pair[0]
        elif len(loads) == 1:
            version, active = loads.pop()
            if active >= version or self._active(sandbox, version, end):
                if len(submitted) == 1:
                    pair = submitted.pop()
                    if pair[0] == version:
                        self.submitted[sandbox] = pair
                return version
        raise subprocess.CalledProcessError(
            out.returncode, "openshell policy set", "no 'loaded' confirmation"
        )

    def _active(self, sandbox: str, version: int, end: float, *, exact: bool = False) -> bool:
        """Ask until the gateway names this version, or a newer one, as the active one.

        With `exact`, only this version counts, and a newer active version fails at once.

        The gateway marks a version loaded, then moves the active version in a second
        write. The CLI reads once a second and stops at "loaded", so it can stop between
        the two writes and report the old active version (live run, 2026-12-20).
        """
        from services.guard.gen import datamodel_pb2 as dm
        from services.guard.gen import openshell_pb2 as osh
        from services.guard.gen import openshell_pb2_grpc as rpc

        query = osh.GetSandboxPolicyStatusRequest(
            sandbox=sandbox,
            version=version,
            workspace_scope=dm.WorkspaceSelector(workspace=self.workspace),
        )
        end = min(end, time.monotonic() + ACTIVE_WAIT)
        with self.gateway.channel() as channel:
            stub = rpc.OpenShellStub(channel)
            while (left := end - time.monotonic()) > 0:
                got = stub.GetSandboxPolicyStatus(query, timeout=left)
                if exact and got.active_version > version:
                    return False
                if got.revision.version == version and got.active_version >= version:
                    if not exact or got.active_version == version:
                        return True
                    return False
                time.sleep(0.05)
        return False

    def effective(self, sandbox: str, *, timeout: float = 20.0) -> Readback:
        from services.guard.gen import datamodel_pb2 as dm
        from services.guard.gen import openshell_pb2_grpc as rpc

        query = sb.GetSandboxConfigRequest(
            name=sandbox, workspace_scope=dm.WorkspaceSelector(workspace=self.workspace)
        )
        with self.gateway.channel() as channel:
            got = rpc.OpenShellStub(channel).GetSandboxConfig(query, timeout=min(timeout, 20.0))
        return Readback(got.version, got.policy, readback_problem(got, self.workspace))
