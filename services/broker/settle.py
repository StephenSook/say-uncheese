"""Quarantine after a take-back, before anything is deleted (plan task LP14b).

The withdrawal guard binds only the validate phase. A policy write it allowed just
before the withdrawal can still commit just after it and put the picture grant back.
So each affected helper stays quarantined (alive, no grant, nothing released) until all
three hold at the same time:

1. No guarded write is in flight: every UpdateConfig the guard allowed at a ledger
   revision older than the withdrawal has its response in the gateway log.
2. No draft is pending for the helper's sandbox. Pending drafts are rejected first
   (RejectDraftChunk changes no policy, so the guard does not bind it).
3. Two readbacks taken `interval` seconds apart agree: the same version, admitted by
   the gateway, and no withdrawn rule granted.

A readback that grants a withdrawn rule again is a late commit. The replacement policy
is pushed again and the wait starts over. Past `max_pushes` repushes, or past the
deadline, the helper is `could_not_settle`, and the take-back deletes nothing.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import grpc

# A failed read of the logs or the gateway is never read as "nothing in flight" or "no
# draft": the helper stays held, and the deadline turns it into could_not_settle.
UNAVAILABLE = (OSError, ValueError, grpc.RpcError)

SETTLED = "settled"
NOT_SETTLED = "could_not_settle"
REJECT_REASON = "The picture was taken back."

# One gateway log line belongs to one request span:
# `request{method=POST path="/openshell.v1.OpenShell/UpdateConfig" request_id="..." ...}`.
_REQUEST = re.compile(r'request\{[^}]*\bpath="(?P<path>[^"]+)"[^}]*\brequest_id="(?P<rid>[^"]+)"')
_EVALUATED = re.compile(
    r"gateway interceptor evaluated .*binding_id=validate-(?P<method>[A-Za-z]+) .*"
    r'log_annotations=\{[^}]*"decision_id": "(?P<did>[0-9a-f]+)"'
)
_RESPONSE = re.compile(r"openshell_server::multiplex: response\b")
# The gateway prints this once each time its process starts, after its UTC time, e.g.
# `2026-12-18T16:32:57.868512Z  INFO openshell_server::cli: Starting OpenShell server bind=...`
_STARTED = re.compile(
    r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2}))\s+INFO "
    r"openshell_server::cli: Starting OpenShell server\b"
)
# Clock allowance between the guard's decision times and the gateway's log times.
CLOCK_MARGIN = timedelta(seconds=10)


def _time(value) -> datetime | None:
    try:
        got = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None
    return got if got is not None and got.tzinfo is not None else None


def _process_start(text: str) -> datetime | None:
    """When the current gateway process started, less the clock margin: the time of the
    last startup line in its log. None (skip nothing) when the log has no startup line,
    for example after a rotation."""
    starts = [m[1] for m in map(_STARTED.match, text.splitlines()) if m]
    got = _time(starts[-1]) if starts else None
    return got - CLOCK_MARGIN if got is not None else None


class Readbacks(Protocol):
    def push(self, sandbox: str, policy_path: Path) -> int: ...
    def effective(self, sandbox: str) -> Any: ...


class Drafts(Protocol):
    def pending(self, sandbox: str) -> list[str]: ...
    def reject(self, sandbox: str, chunk_id: str, reason: str) -> None: ...


def writes_in_flight(decisions: Path, gateway_log: Path, revision: int) -> list[str]:
    """Decision ids of guarded writes the guard allowed at or below ledger `revision`
    whose request has not answered yet, as far as the two logs show.

    `revision` is the ledger revision read right after this run's withdrawal committed.
    A retry can add a withdrawn rule without a new revision, so a decision made at that
    same revision may predate the rule: it counts too. A decision at a later revision
    was checked against the rule.

    Every guarded method counts, not only UpdateConfig: approving, editing or undoing a
    draft, and the sandbox and provider calls, can all bring a grant back. The guard
    writes each decision row while it holds the ledger's writer slot, so once the
    withdrawal has committed, every decision made before it is already in the file.

    A decision counts as answered only when its request's response line comes after its
    own evaluation line, on the same path. A decision the gateway has not logged yet, a
    request id seen on more than one evaluation or response, and a row that cannot be
    read all count as in flight: the quarantine waits rather than guess.

    One exception keeps a restarted gateway from stalling every take-back: a decision
    made more than CLOCK_MARGIN before the current gateway process printed its startup
    line was made for an earlier process, and its request ended with that process. The
    anchor is the gateway's own startup line, never just the first line of the log; a
    log with no startup line skips nothing, and a decision with no readable, zone-aware
    time always counts.
    """
    log = Path(gateway_log)
    text = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""
    start = _process_start(text)
    allowed: list[str] = []
    for line in Path(decisions).read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            allowed.append("(unreadable decision row)")
            continue
        if not isinstance(row, dict):
            allowed.append("(unreadable decision row)")
            continue
        if row.get("phase", "validate") == "validate" and row.get("decision") == "allow":
            rev = row.get("ledger_revision")
            made = _time(row.get("time"))
            if start is not None and made is not None and made < start:
                continue  # decided for an earlier gateway process
            if not isinstance(rev, int) or rev <= revision:
                allowed.append(str(row.get("decision_id")))
    if not allowed:
        return []
    evaluations: dict[str, list[tuple[int, str, str]]] = {}  # rid -> (line, path, did)
    responses: dict[str, list[tuple[int, str]]] = {}  # rid -> (line, path)
    for number, line in enumerate(text.splitlines()):
        span = _REQUEST.search(line)
        if not span:
            continue
        evaluated = _EVALUATED.search(line)
        if evaluated:
            evaluations.setdefault(span["rid"], []).append((number, span["path"], evaluated["did"]))
        elif _RESPONSE.search(line):
            responses.setdefault(span["rid"], []).append((number, span["path"]))
    answered: set[str] = set()
    for rid, seen in evaluations.items():
        got = responses.get(rid, [])
        if len(seen) != 1 or len(got) != 1:
            continue  # ambiguous: every decision under this id stays in flight
        (at, path, did), (reply, reply_path) = seen[0], got[0]
        if reply > at and reply_path == path:
            answered.add(did)
    return [d for d in allowed if d not in answered]


@dataclass
class Settle:
    policies: Readbacks
    drafts: Drafts
    in_flight: Callable[[int], list[str]]
    grants: Callable[[Any, list[dict]], list[str]]
    interval: float = 2.0
    deadline: float = 60.0
    max_pushes: int = 3
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic

    def _reject_pending(self, sandbox: str, record: Callable[..., Any]) -> None:
        for chunk_id in self.drafts.pending(sandbox):
            self.drafts.reject(sandbox, chunk_id, REJECT_REASON)
            record("quarantine.draft_rejected", chunk_id=chunk_id)

    def final_check(
        self, sandbox: str, rules: list[dict], revision: int, floor: int = 0
    ) -> str | None:
        """One last look right before a purge: why the helper is not settled, or None.
        No waiting and no push here; the caller holds the ledger's writer slot."""
        try:
            if self.drafts.pending(sandbox):
                return "a draft is pending"
            if self.in_flight(revision):
                return "a write is in flight"
            got = self.policies.effective(sandbox)
        except UNAVAILABLE as error:
            return type(error).__name__
        if got.problem:
            return got.problem
        if got.version < floor:
            return "older than the newest version seen"
        try:
            left = self.grants(got.policy, rules)
        except Exception as error:  # a reason, so nothing is purged
            return f"grant check failed: {error!r}"
        return "the grant came back" if left else None

    def _quiet(self, sandbox: str, revision: int) -> bool:
        return not self.drafts.pending(sandbox) and not self.in_flight(revision)

    def settle(
        self,
        sandbox: str,
        policy_path: Path,
        rules: list[dict],
        revision: int,
        record: Callable[..., Any],
        floor: int = 0,
    ) -> str:
        """Hold one helper until it is settled, repushing on a late grant. Returns
        `settled` or `could_not_settle`; every step is written through `record`.

        `floor` is the version the take-back already verified for this helper: no
        readback older than it, or than any newer version seen here, counts."""
        end = self.clock() + self.deadline
        pushes = 0

        def pause() -> None:
            self.sleep(min(self.interval, max(0.0, end - self.clock())))

        agreed: int | None = None  # the version the previous clean readback showed
        while self.clock() < end:
            try:
                self._reject_pending(sandbox, record)
                busy = self.in_flight(revision)
                got = None if busy else self.policies.effective(sandbox)
            except UNAVAILABLE as error:
                record("quarantine.readback_unusable", reason=type(error).__name__)
                agreed = None
                pause()
                continue
            if busy:
                record("quarantine.write_in_flight", decisions=sorted(busy))
                agreed = None
                pause()
                continue
            # An unusable or stale readback proves nothing, either way: set it aside
            # before looking for a grant, so a lagging gateway cannot use up the pushes.
            problem = got.problem or (
                "older than the newest version seen" if got.version < floor else None
            )
            if problem:
                record("quarantine.readback_unusable", reason=problem)
                agreed = None
                pause()
                continue
            try:
                left = self.grants(got.policy, rules)
            except Exception as error:  # recorded; the helper stays held
                record("quarantine.could_not_settle", reason=f"grant check failed: {error!r}")
                return NOT_SETTLED
            if left:
                record("quarantine.late_grant_found", rules=left, version=got.version)
                if pushes >= self.max_pushes:
                    record("quarantine.could_not_settle", reason="the grant keeps coming back")
                    return NOT_SETTLED
                try:
                    version = self.policies.push(sandbox, policy_path)
                except Exception as error:  # recorded; the helper stays held
                    record("quarantine.could_not_settle", reason=f"push failed: {error!r}")
                    return NOT_SETTLED
                pushes += 1
                floor = max(floor, version)
                record("quarantine.repushed", version=version)
                agreed = None
                continue
            floor = got.version
            if agreed is not None and agreed == got.version:
                try:
                    quiet = self._quiet(sandbox, revision)
                except UNAVAILABLE as error:
                    record("quarantine.readback_unusable", reason=type(error).__name__)
                    quiet = False
                if quiet and self.clock() < end:
                    record("quarantine.settled", version=got.version, repushes=pushes)
                    return SETTLED
            agreed = got.version
            pause()
        record("quarantine.could_not_settle", reason="deadline passed")
        return NOT_SETTLED


def for_gateway(
    gateway,
    policies: Readbacks,
    grants,
    decisions: Path,
    gateway_log: Path,
    workspace: str = "default",
    **options,
) -> Settle:
    """The quarantine the take-back uses in production: drafts through the gateway, writes
    in flight from the guard's decision log joined to the gateway's log."""
    return Settle(
        policies=policies,
        drafts=GatewayDrafts(gateway, workspace),
        in_flight=lambda revision: writes_in_flight(decisions, gateway_log, revision),
        grants=grants,
        **options,
    )


class GatewayDrafts:
    """Pending drafts of one sandbox, through a running gateway."""

    def __init__(self, gateway, workspace: str = "default"):
        self.gateway = gateway
        self.workspace = workspace

    def _stub(self, channel):
        from services.guard.gen import openshell_pb2_grpc as rpc

        return rpc.OpenShellStub(channel)

    def pending(self, sandbox: str) -> list[str]:
        from services.guard.gen import datamodel_pb2 as dm
        from services.guard.gen import openshell_pb2 as api

        request = api.GetDraftPolicyRequest(
            sandbox=sandbox,
            workspace_scope=dm.WorkspaceSelector(workspace=self.workspace),
            status_filter="pending",
        )
        with self.gateway.channel() as channel:
            chunks: Iterable = self._stub(channel).GetDraftPolicy(request, timeout=10).chunks
        return [c.id for c in chunks]

    def reject(self, sandbox: str, chunk_id: str, reason: str) -> None:
        from services.guard.gen import datamodel_pb2 as dm
        from services.guard.gen import openshell_pb2 as api

        request = api.RejectDraftChunkRequest(
            sandbox=sandbox,
            workspace_scope=dm.WorkspaceSelector(workspace=self.workspace),
            chunk_id=chunk_id,
            reason=reason,
        )
        with self.gateway.channel() as channel:
            self._stub(channel).RejectDraftChunk(request, timeout=10)
