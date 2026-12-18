"""Take a picture back from every helper that may hold it, in causal order (plan task LP14).

1. Commit. `ledger.take_back` supersedes every pending version that used the picture and
   writes the withdrawn rule in the same transaction. The withdrawal guard reads that same
   ledger, so a re-grant is refused from this moment. Then the picture origin stops
   admitting new requests (open responses keep running). Nothing is deleted.
2. Cut. Each dependent helper gets its replacement policy (`openshell policy set --wait`),
   and the effective policy is read back. The readback must pass the gateway admission
   checks the guard makes, come from the sandbox's own policy, show the pushed version or
   newer, and hold no rule that matches the withdrawn one. OpenShell, not our app, closes
   an open download here.
3. to 5. The three facts per helper, each recorded as observed, whatever it shows: the cut,
   the denied refetch with the refused re-grant, and the rebuild. A re-grant result counts
   only while the guard is alive; otherwise it is `could_not_check`.
6. Quarantine is LP14b.
7. Delete. Origin bytes are purged only after every helper, in this attempt, had a clean
   readback and all of its facts recorded. Sandboxes go at workshop end, under the same
   rule.

Every step appends one event to `events.jsonl`. Each event names its workshop, asset and
withdrawal revision. Each attempt starts with a start event, and every order rule is
checked over the current attempt only, so an earlier attempt's history can neither unlock
nor block this one. A retry counts as finished only when the latest attempt for this
withdrawal ended in a complete receipt whose fingerprint matches today's inputs: the
origin, the withdrawn rule, and for each helper its id, sandbox and replacement policy.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from services.guard import matching
from services.guard.gen import sandbox_pb2 as sb
from services.guard.ledger_adapter import Rule

FACT_EVENTS = {
    "cut": {"cut": "download.cut", "not_cut": "download.not_cut"},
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
    "rebuild": {"rebuilt": "card.rebuilt", "not_rebuilt": "card.not_rebuilt"},
}
FACT_NAMES = {name for names in FACT_EVENTS.values() for name in names.values()}
CONFIRMED = {"download.cut", "fetch.denied", "regrant.refused", "card.rebuilt"}
FACT_KINDS = {"download", "fetch", "regrant", "card"}
STARTS = ("takeback.committed", "takeback.resumed")
DELETIONS = ("picture.purged", "sandbox.destroyed")
READBACKS = {
    "policy.clean",
    "policy.readback_unusable",
    "policy.readback_stale",
    "policy.still_grants",
}
KNOWN_EVENTS = {
    *STARTS,
    *DELETIONS,
    *FACT_NAMES,
    *READBACKS,
    "origin.closed_to_new_requests",
    "record.unreadable_lines",
    "policy.loaded",
    "takeback.interrupted",
    "takeback.repeat",
    "receipt.ready",
}
# Fields every event row owns. Callers cannot set them; observation evidence is nested.
RESERVED = frozenset({"event", "workshop", "asset", "revision", "time"})
WHOLE_POLICY = "(whole policy)"
LOADED_LINE = re.compile(r"(?:\u2713\s+)?Policy version (\d+) loaded \(active version: (\d+)\)")
EVIDENCE_LIMIT = 16 * 1024  # bytes of JSON per observation; larger evidence is summarised
LOCK_TIMEOUT = 120.0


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
    def push(self, sandbox: str, policy_path: Path) -> int: ...
    def effective(self, sandbox: str) -> Readback: ...


class Picture(Protocol):
    def takeback(self, asset_id: str) -> None: ...
    def purge(self, asset_id: str) -> None: ...


class Facts(Protocol):
    def cut(self, helper: HelperBinding) -> Observation: ...
    def denial(self, helper: HelperBinding) -> tuple[Observation, Observation]: ...
    def rebuild(self, helper: HelperBinding) -> Observation: ...


@dataclass
class Report:
    asset_id: str
    changed: bool
    status: str  # complete, incomplete, already_taken_back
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


def binding_print(helper: HelperBinding) -> str:
    """Fingerprint of a helper as this attempt will treat it: id, sandbox, policy bytes."""
    policy = Path(helper.replacement_policy).read_bytes()
    return _digest(helper.helper_id.encode(), helper.sandbox.encode(), policy)


def inputs_print(origin_id: str, rule: dict) -> str:
    """Fingerprint of the take-back's own inputs: the origin id and the withdrawn rule."""
    canonical = json.dumps(rule, sort_keys=True, separators=(",", ":"), default=str)
    return _digest(origin_id.encode(), canonical.encode())


def _current_attempt(events: list[dict]) -> list[dict]:
    """Events from the last start event on; empty if the record has none."""
    for i in range(len(events) - 1, -1, -1):
        if events[i].get("event") in STARTS:
            return events[i:]
    return []


def _helper_state(events: list[dict]) -> tuple[dict[str, set[str]], set[str]]:
    """Per helper: the fact kinds recorded after one of its loads, and whether its latest
    readback was clean."""
    loaded: set[str] = set()
    kinds: dict[str, set[str]] = {}
    latest: dict[str, str] = {}
    for e in events:
        helper, name = e.get("helper"), e.get("event")
        if helper is None:
            continue
        if name == "policy.loaded":
            loaded.add(helper)
            latest.pop(helper, None)
        elif name in READBACKS and helper in loaded:
            latest[helper] = name
        elif name in FACT_NAMES and helper in loaded:
            kinds.setdefault(helper, set()).add(name.split(".")[0])
    clean = {h for h, name in latest.items() if name == "policy.clean"}
    return kinds, clean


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
    loaded: set[str] = set()
    for e in attempt:
        helper, name = e.get("helper"), e.get("event")
        if helper is None:
            continue
        if name == "policy.loaded":
            loaded.add(helper)
        elif (name in FACT_NAMES or name in READBACKS) and helper not in loaded:
            problems.append(f"{name} for {helper} came before its policy.loaded")
    kinds, _ = _helper_state(attempt)
    for helper in helper_ids:
        if kinds.get(helper, set()) != FACT_KINDS:
            problems.append(f"{helper} is missing a fact: has {sorted(kinds.get(helper, set()))}")
    for i, name in enumerate(names):
        if name in DELETIONS:
            kinds_before, clean_before = _helper_state(attempt[:i])
            if any(kinds_before.get(h, set()) != FACT_KINDS for h in helper_ids):
                problems.append(f"{name} came before every helper's three facts")
            if any(h not in clean_before for h in helper_ids):
                problems.append(f"{name} came before every helper's clean readback")
    return problems


def check_order(events: list[dict], helper_ids: list[str]) -> list[str]:
    """Order problems in the latest attempt of a finished take-back record."""
    return order_problems(_current_attempt(events), helper_ids, finished=True)


def _bounded(evidence: dict) -> dict:
    """Observation evidence as plain JSON, or a summary if it cannot be stored as such."""
    try:
        text = json.dumps(evidence, default=str, sort_keys=True)
    except (TypeError, ValueError, RecursionError):
        return {"unserializable": type(evidence).__name__}
    if len(text) > EVIDENCE_LIMIT:
        return {"too_large": len(text), "sha256": hashlib.sha256(text.encode()).hexdigest()}
    return json.loads(text)


def readback_problem(config, workspace: str) -> str | None:
    """Why a GetSandboxConfig answer cannot prove the helper's policy, or None.

    Mirrors the admission checks the guard makes (services/guard/matching.py
    lifecycle_endpoints), and is stricter in one way: the policy must come from the
    sandbox itself, because a gateway-global policy is not the one this take-back pushed.
    """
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


@dataclass
class TakeBack:
    workshop_id: str
    ledger: Any
    picture: Picture
    policies: Policies
    facts: Facts
    guard_alive: Callable[[], bool]
    evidence: Path
    lock_timeout: float = LOCK_TIMEOUT

    def __post_init__(self) -> None:
        if not self.workshop_id:
            raise ValueError("Give the take-back the workshop id its record belongs to.")
        self.evidence = Path(self.evidence)
        self.events: list[dict] = []
        self.attempt_start = 0
        self.asset: str | None = None
        self.revision: int | None = None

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
        return row

    def _fact(self, kind: str, helper: HelperBinding, obs: Observation) -> str:
        names = FACT_EVENTS[kind]
        if not isinstance(obs, Observation) or obs.status not in names:
            raise ValueError(f"unknown {kind} observation: {getattr(obs, 'status', obs)!r}")
        name = names[obs.status]
        self._event(name, helper=helper.helper_id, evidence=_bounded(obs.evidence))
        return name

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """One take-back at a time per record, across processes on this host."""
        self.evidence.mkdir(mode=0o700, parents=True, exist_ok=True)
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

    # -- steps -------------------------------------------------------------------
    def _saved(self, revision: int) -> tuple[list[dict], int]:
        """This withdrawal's events from earlier attempts, and how many lines were unreadable.

        An unreadable line is skipped. That can only make a retry do more work, never less,
        because finishing requires a readable complete receipt at the end of the latest
        attempt.
        """
        path = self.evidence / "events.jsonl"
        if not path.exists():
            return [], 0
        rows, bad = [], 0
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                bad += 1
                continue
            if not isinstance(row, dict):
                bad += 1
                continue
            if (row.get("workshop"), row.get("asset"), row.get("revision")) == (
                self.workshop_id,
                self.asset,
                revision,
            ):
                rows.append(row)
        return rows, bad

    def _finished(self, helpers: list[HelperBinding], inputs: str) -> bool:
        """True only if the latest attempt ended in a complete receipt for these inputs."""
        names = [e.get("event") for e in self.events]
        receipts = [i for i, n in enumerate(names) if n == "receipt.ready"]
        starts = [i for i, n in enumerate(names) if n in STARTS]
        if not receipts or (starts and starts[-1] > receipts[-1]):
            return False
        receipt = self.events[receipts[-1]]
        covered = receipt.get("helpers")
        if receipt.get("status") != "complete" or receipt.get("inputs") != inputs:
            return False
        if not isinstance(covered, dict):
            return False
        return all(covered.get(h.helper_id) == binding_print(h) for h in helpers)

    @staticmethod
    def _check_helpers(helpers: list[HelperBinding]) -> list[str]:
        ids = [h.helper_id for h in helpers]
        if not ids:
            raise ValueError("Give every helper that may hold the grant.")
        if len(set(ids)) != len(ids):
            raise ValueError("Give each helper once.")
        return ids

    def _commit(self, asset_id, origin_id, rule, helpers):
        before = self.ledger.revision
        result = self.ledger.take_back(asset_id, rule=rule)
        # A repeat returns the earlier withdrawal's revision, which is never above `before`.
        fresh = result.revision > before
        self.asset, self.revision = asset_id, result.revision
        # Close the origin before reading or writing the record, so an unreadable or
        # unwritable record never leaves the picture served. Idempotent at the origin.
        self.picture.takeback(origin_id)
        self.events, unreadable = ([], 0) if fresh else self._saved(result.revision)
        inputs = inputs_print(origin_id, rule)
        if not fresh and self._finished(helpers, inputs):
            return result, "done"
        self.attempt_start = len(self.events)
        self._event(
            "takeback.committed" if fresh else "takeback.resumed",
            inputs=inputs,
            superseded=result.superseded,
            replacements=result.replacements,
        )
        if unreadable:
            self._event("record.unreadable_lines", count=unreadable)
        self._event("origin.closed_to_new_requests", origin_id=origin_id)
        return result, "fresh" if fresh else "resumed"

    def commit(self, asset_id: str, origin_id: str, rule: dict, helpers: list[HelperBinding]):
        """Withdraw in the ledger, then close the origin to new requests.

        `asset_id` is the picture's SHA-256 (the ledger key); `origin_id` its origin id.
        Returns the ledger result and one of: "fresh" (this call withdrew), "resumed"
        (the ledger already had this withdrawal but its latest attempt did not finish
        complete for these inputs, so the steps run again), "done".
        """
        self._check_helpers(helpers)
        with self._locked():
            return self._commit(asset_id, origin_id, rule, helpers)

    def cut(self, helper: HelperBinding, rule: dict) -> bool:
        version = self.policies.push(helper.sandbox, helper.replacement_policy)
        self._event("policy.loaded", helper=helper.helper_id, version=version)
        got = self.policies.effective(helper.sandbox)
        if got.problem:
            self._event("policy.readback_unusable", helper=helper.helper_id, reason=got.problem)
            return False
        if got.version < version:
            self._event(
                "policy.readback_stale", helper=helper.helper_id, pushed=version, read=got.version
            )
            return False
        left = still_granted(got.policy, rule)
        if left:
            self._event("policy.still_grants", helper=helper.helper_id, rules=left)
            return False
        self._event("policy.clean", helper=helper.helper_id, version=got.version)
        return True

    def gather(self, helper: HelperBinding) -> list[str]:
        got = [self._fact("cut", helper, self.facts.cut(helper))]
        fetch, regrant = self.facts.denial(helper)
        got.append(self._fact("fetch", helper, fetch))
        try:
            alive = bool(self.guard_alive())
        except Exception:  # noqa: BLE001 - an unreachable guard is a result, not a crash
            alive = False
        if not alive:
            regrant = Observation("could_not_check", {"reason": "guard not answering"})
        got.append(self._fact("regrant", helper, regrant))
        got.append(self._fact("rebuild", helper, self.facts.rebuild(helper)))
        return got

    def _purge(self, origin_id: str, helpers: list[HelperBinding]) -> None:
        # Check the attempt as it would read with this deletion in it, so the rule for
        # deletions (every helper clean and with all its facts) applies now.
        attempt = [*self.events[self.attempt_start :], {"event": "picture.purged"}]
        problems = order_problems(attempt, self._check_helpers(helpers), finished=False)
        if problems:
            raise OrderError("; ".join(problems))
        self.picture.purge(origin_id)
        self._event("picture.purged", origin_id=origin_id)

    def purge(self, origin_id: str, helpers: list[HelperBinding]) -> None:
        """Delete the origin bytes, only if this attempt's order allows it."""
        with self._locked():
            self._purge(origin_id, helpers)

    # -- the whole take-back -----------------------------------------------------------
    def run(
        self, asset_id: str, origin_id: str, rule: dict, helpers: list[HelperBinding]
    ) -> Report:
        ids = self._check_helpers(helpers)
        with self._locked():
            result, state = self._commit(asset_id, origin_id, rule, helpers)
            if state == "done":
                row = self._event("takeback.repeat", helpers=sorted(ids))
                return Report(asset_id, False, "already_taken_back", result.revision, [], [], [row])
            try:
                clean = [self.cut(h, rule) for h in helpers]
                facts = [n for h in helpers for n in self.gather(h)]
                complete = all(clean) and all(n in CONFIRMED for n in facts)
                if all(clean):
                    self._purge(origin_id, helpers)
            except Exception as exc:
                self._event("takeback.interrupted", error=type(exc).__name__)
                raise
            status = "complete" if complete else "incomplete"
            self._event(
                "receipt.ready",
                status=status,
                inputs=inputs_print(origin_id, rule),
                helpers={h.helper_id: binding_print(h) for h in helpers},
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


class GatewayPolicies:
    """Push and read back helper policies through a running gateway."""

    def __init__(self, gateway, workspace: str = "default"):
        self.gateway = gateway
        self.workspace = workspace

    def push(self, sandbox: str, policy_path: Path) -> int:
        out = self.gateway.run(
            "policy", "set", sandbox, "--policy", str(policy_path), "--yes", "--wait",
            timeout=120.0,
        )  # fmt: skip
        # Only a whole stdout line counts, so an error message that quotes the phrase
        # (or a phrase split across stdout and stderr) is never a confirmation.
        for line in out.stdout.splitlines():
            loaded = LOADED_LINE.fullmatch(line.strip())
            if loaded and int(loaded[2]) >= int(loaded[1]):
                return int(loaded[1])
        raise subprocess.CalledProcessError(
            out.returncode, "openshell policy set", "no 'loaded' confirmation"
        )

    def effective(self, sandbox: str) -> Readback:
        from services.guard.gen import datamodel_pb2 as dm
        from services.guard.gen import openshell_pb2_grpc as rpc

        query = sb.GetSandboxConfigRequest(
            name=sandbox, workspace_scope=dm.WorkspaceSelector(workspace=self.workspace)
        )
        with self.gateway.channel() as channel:
            got = rpc.OpenShellStub(channel).GetSandboxConfig(query, timeout=20)
        return Readback(got.version, got.policy, readback_problem(got, self.workspace))
