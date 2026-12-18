"""Take a picture back from every helper that may hold it, in causal order (plan task LP14).

1. Commit. `ledger.take_back` supersedes every pending version that used the picture and
   writes the withdrawn rule in the same transaction. The withdrawal guard reads that same
   ledger, so a re-grant is refused from this moment. Then the picture origin stops
   admitting new requests (open responses keep running). Nothing is deleted.
2. Cut. Each dependent helper gets its replacement policy (`openshell policy set --wait`),
   and the effective policy is read back: it must hold no rule that matches the withdrawn
   one. OpenShell, not our app, closes an open download here.
3. to 5. The three facts per helper, each recorded as observed, whatever it shows: the cut,
   the denied refetch with the refused re-grant, and the rebuild. A re-grant result counts
   only while the guard is alive; otherwise it is `could_not_check`.
6. Quarantine is LP14b.
7. Delete. Origin bytes are purged only after every helper's three facts are recorded and
   every readback came back clean. Sandboxes go at workshop end, under the same rule.

Every step appends one event to `events.jsonl`. Each event names its workshop, asset and
withdrawal revision, so a retry reads only its own withdrawal's record, and a retry counts
as finished only when an earlier receipt for that withdrawal was complete and covered every
helper it is asked about now. `check_order` checks the order from the same record, so the
receipt and the tests read the same thing.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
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
KNOWN_EVENTS = {
    *STARTS,
    *DELETIONS,
    *FACT_NAMES,
    "origin.closed_to_new_requests",
    "record.unreadable_lines",
    "policy.loaded",
    "policy.readback_stale",
    "policy.still_grants",
    "takeback.interrupted",
    "takeback.repeat",
    "receipt.ready",
}
# Fields every event row owns. Callers cannot set them; observation evidence is nested.
RESERVED = frozenset({"event", "workshop", "asset", "revision", "time"})
WHOLE_POLICY = "(whole policy)"
LOADED_LINE = re.compile(r"(?:\u2713\s+)?Policy version (\d+) loaded \(active version: (\d+)\)")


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


class Policies(Protocol):
    def push(self, sandbox: str, policy_path: Path) -> int: ...
    def effective(self, sandbox: str) -> tuple[int, Any]: ...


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


def _fact_kinds(events: list[dict]) -> dict[str, set[str]]:
    """Fact kinds each helper has, counting only known facts after one of its policy loads."""
    loaded: set[str] = set()
    kinds: dict[str, set[str]] = {}
    for e in events:
        helper, name = e.get("helper"), e.get("event")
        if helper is None:
            continue
        if name == "policy.loaded":
            loaded.add(helper)
        elif name in FACT_NAMES and helper in loaded:
            kinds.setdefault(helper, set()).add(name.split(".")[0])
    return kinds


def order_problems(events: list[dict], helper_ids: list[str], *, finished: bool) -> list[str]:
    """Problems with the causal order of a take-back's events; empty means it held.

    `finished` also requires the record to end with its receipt. A retry after a crash
    appends to the same record, so the rule for a deletion is that every helper already
    had all of its facts at that point, not that no fact comes after it.
    """
    names = [e.get("event") for e in events]
    problems: list[str] = []
    for name in sorted({n for n in names if n not in KNOWN_EVENTS}, key=str):
        problems.append(f"unknown event {name!r}")
    if not names or names[0] not in STARTS:
        problems.append("takeback.committed (or takeback.resumed) must come first")
    if finished and (not names or names[-1] != "receipt.ready"):
        problems.append("receipt.ready must come last")
    loaded: set[str] = set()
    for e in events:
        helper, name = e.get("helper"), e.get("event")
        if helper is None:
            continue
        if name == "policy.loaded":
            loaded.add(helper)
        elif name in FACT_NAMES and helper not in loaded:
            problems.append(f"{name} for {helper} came before its policy.loaded")
    have = _fact_kinds(events)
    for helper in helper_ids:
        if have.get(helper, set()) != FACT_KINDS:
            problems.append(f"{helper} is missing a fact: has {sorted(have.get(helper, set()))}")
    for i, name in enumerate(names):
        if name in DELETIONS:
            before = _fact_kinds(events[:i])
            if any(before.get(h, set()) != FACT_KINDS for h in helper_ids):
                problems.append(f"{name} came before every helper's three facts")
    return problems


def check_order(events: list[dict], helper_ids: list[str]) -> list[str]:
    """Order problems in a finished take-back record."""
    return order_problems(events, helper_ids, finished=True)


@dataclass
class TakeBack:
    workshop_id: str
    ledger: Any
    picture: Picture
    policies: Policies
    facts: Facts
    guard_alive: Callable[[], bool]
    evidence: Path

    def __post_init__(self) -> None:
        if not self.workshop_id:
            raise ValueError("Give the take-back the workshop id its record belongs to.")
        self.evidence = Path(self.evidence)
        self.events: list[dict] = []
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
        self.evidence.mkdir(parents=True, exist_ok=True)
        with (self.evidence / "events.jsonl").open("a", encoding="utf-8") as f:
            f.write(line)
            f.flush()
            os.fsync(f.fileno())
        self.events.append(row)
        return row

    def _fact(self, kind: str, helper: HelperBinding, obs: Observation) -> str:
        names = FACT_EVENTS[kind]
        if not isinstance(obs, Observation) or obs.status not in names:
            raise ValueError(f"unknown {kind} observation: {getattr(obs, 'status', obs)!r}")
        name = names[obs.status]
        self._event(name, helper=helper.helper_id, evidence=dict(obs.evidence))
        return name

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """One take-back at a time per record, across processes on this host."""
        self.evidence.mkdir(parents=True, exist_ok=True)
        with (self.evidence / ".lock").open("a") as lock:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    # -- steps -------------------------------------------------------------------
    def _saved(self, revision: int) -> tuple[list[dict], int]:
        """This withdrawal's events from earlier attempts, and how many lines were unreadable.

        An unreadable line is skipped. That can only make a retry do more work, never less,
        because finishing requires a readable complete receipt.
        """
        path = self.evidence / "events.jsonl"
        if not path.exists():
            return [], 0
        rows, bad = [], 0
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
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

    def _finished(self, helper_ids: list[str]) -> bool:
        for e in self.events:
            if e.get("event") == "receipt.ready" and e.get("status") == "complete":
                covered = e.get("helpers")
                if isinstance(covered, list) and set(helper_ids) <= set(covered):
                    return True
        return False

    def commit(self, asset_id: str, origin_id: str, rule: dict, helper_ids: list[str] = ()):
        """Withdraw in the ledger, then close the origin to new requests.

        `asset_id` is the picture's SHA-256 (the ledger key); `origin_id` its origin id.
        Returns the ledger result and one of: "fresh" (this call withdrew), "resumed"
        (the ledger already had this withdrawal but no attempt finished complete for
        these helpers, so the steps run again), "done" (an earlier attempt's receipt for
        this withdrawal was complete and covered every helper in `helper_ids`).
        """
        before = self.ledger.revision
        result = self.ledger.take_back(asset_id, rule=rule)
        # A repeat returns the earlier withdrawal's revision, which is never above `before`.
        fresh = result.revision > before
        self.asset, self.revision = asset_id, result.revision
        self.events, unreadable = ([], 0) if fresh else self._saved(result.revision)
        if not fresh and self._finished(list(helper_ids)):
            return result, "done"
        # Close the origin before writing anything: if the record cannot be written, the
        # picture is still no longer served. Idempotent at the origin, so a resumed
        # take-back closes it again in case a crash landed between the ledger and here.
        self.picture.takeback(origin_id)
        self._event(
            "takeback.committed" if fresh else "takeback.resumed",
            superseded=result.superseded,
            replacements=result.replacements,
        )
        if unreadable:
            self._event("record.unreadable_lines", count=unreadable)
        self._event("origin.closed_to_new_requests", origin_id=origin_id)
        return result, "fresh" if fresh else "resumed"

    def cut(self, helper: HelperBinding, rule: dict) -> bool:
        version = self.policies.push(helper.sandbox, helper.replacement_policy)
        self._event("policy.loaded", helper=helper.helper_id, version=version)
        read_version, policy = self.policies.effective(helper.sandbox)
        if read_version < version:
            self._event(
                "policy.readback_stale", helper=helper.helper_id, pushed=version, read=read_version
            )
            return False
        left = still_granted(policy, rule)
        if left:
            self._event("policy.still_grants", helper=helper.helper_id, rules=left)
            return False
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

    def purge(self, origin_id: str, helpers: list[HelperBinding]) -> None:
        problems = order_problems(self.events, self._ids(helpers), finished=False)
        if problems:
            raise OrderError("; ".join(problems))
        self.picture.purge(origin_id)
        self._event("picture.purged", origin_id=origin_id)

    @staticmethod
    def _ids(helpers: list[HelperBinding]) -> list[str]:
        return [h.helper_id for h in helpers]

    # -- the whole take-back -----------------------------------------------------------
    def run(
        self, asset_id: str, origin_id: str, rule: dict, helpers: list[HelperBinding]
    ) -> Report:
        ids = self._ids(helpers)
        if len(set(ids)) != len(ids):
            raise ValueError("Give each helper once.")
        with self._locked():
            result, state = self.commit(asset_id, origin_id, rule, ids)
            if state == "done":
                row = self._event("takeback.repeat", helpers=sorted(ids))
                return Report(asset_id, False, "already_taken_back", result.revision, [], [], [row])
            try:
                clean = [self.cut(h, rule) for h in helpers]
                facts = [n for h in helpers for n in self.gather(h)]
            except Exception as exc:
                self._event("takeback.interrupted", error=type(exc).__name__)
                raise
            complete = all(clean) and all(n in CONFIRMED for n in facts)
            if all(clean):
                self.purge(origin_id, helpers)
            status = "complete" if complete else "incomplete"
            self._event("receipt.ready", status=status, helpers=sorted(ids), facts=facts)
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

    def effective(self, sandbox: str):
        from services.guard.gen import datamodel_pb2 as dm
        from services.guard.gen import openshell_pb2_grpc as rpc

        query = sb.GetSandboxConfigRequest(
            name=sandbox, workspace_scope=dm.WorkspaceSelector(workspace=self.workspace)
        )
        with self.gateway.channel() as channel:
            got = rpc.OpenShellStub(channel).GetSandboxConfig(query, timeout=20)
        return got.version, got.policy
