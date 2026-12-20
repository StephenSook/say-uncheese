"""Quarantine after a take-back, before anything is deleted (plan task LP14b).

The withdrawal guard binds only the validate phase. A policy write it allowed just
before the withdrawal can still commit just after it and put the picture grant back.
So each affected helper stays quarantined (alive, no grant, nothing released) until all
three hold at the same time:

1. No guarded write is in flight: every allowed write has its response in the gateway log.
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
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Thread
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


class Readbacks(Protocol):
    def push(self, sandbox: str, policy_path: Path, *, timeout: float = 120.0) -> int: ...
    def effective(self, sandbox: str, *, timeout: float = 20.0) -> Any: ...


class Drafts(Protocol):
    def pending(self, sandbox: str, *, timeout: float = 10.0) -> list[str]: ...
    def reject(
        self, sandbox: str, chunk_id: str, reason: str, *, timeout: float = 10.0
    ) -> None: ...


LOG_LIMIT = 64 * 1024 * 1024


def _gateway_lines(path: Path, end: float) -> Iterable[str]:
    """Read at most the last LOG_LIMIT bytes. Never match a partial first line."""
    with path.open("rb") as source:
        size = source.seek(0, 2)
        source.seek(max(0, size - LOG_LIMIT))
        if size > LOG_LIMIT:
            source.readline(LOG_LIMIT)
        while source.tell() < size:
            if time.monotonic() >= end:
                raise TimeoutError
            line = source.readline(size - source.tell())
            if not line:
                raise OSError("gateway log shortened during read")
            yield line.decode("utf-8", errors="replace")


def writes_in_flight(
    decisions: Path, gateway_log: Path, offset: int = 0, *, timeout: float = 30.0
) -> list[str]:
    """Allowed writes without a matching gateway response. A withdrawal can gain a rule
    without advancing the revision, so even newer decisions count.

    Every guarded method counts, not only UpdateConfig: approving, editing or undoing a
    draft, and the sandbox and provider calls, can all bring a grant back. The guard
    writes each decision row while it holds the ledger's writer slot, so once the
    withdrawal has committed, every decision made before it is already in the file.

    A decision counts as answered only when its request's response line comes after its
    own evaluation line, on the same path. A decision the gateway has not logged yet, a
    request id seen on more than one evaluation or response, and a row that cannot be
    read all count as in flight: the quarantine waits rather than guess.

    Only the gateway lock proves that decisions before the byte offset belong to
    a process that has exited. Log timestamps cannot prove this.
    """
    end = time.monotonic() + timeout
    if timeout <= 0:
        raise TimeoutError
    allowed: list[str] = []
    with Path(decisions).open("rb") as source:
        if source.seek(0, 2) < offset:
            return ["(decisions file shorter than its epoch)"]
        source.seek(offset)
        for line in source:
            if time.monotonic() >= end:
                raise TimeoutError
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
                allowed.append(str(row.get("decision_id")))
    if time.monotonic() >= end:
        raise TimeoutError
    if not allowed:
        return []
    log = Path(gateway_log)
    if not log.exists():
        return allowed
    evaluations: dict[str, list[tuple[int, str, str]]] = {}  # rid -> (line, path, did)
    responses: dict[str, list[tuple[int, str]]] = {}  # rid -> (line, path)
    for number, line in enumerate(_gateway_lines(log, end)):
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
        if time.monotonic() >= end:
            raise TimeoutError
        got = responses.get(rid, [])
        if len(seen) != 1 or len(got) != 1:
            continue  # ambiguous: every decision under this id stays in flight
        (at, path, did), (reply, reply_path) = seen[0], got[0]
        if reply > at and reply_path == path:
            answered.add(did)
    if time.monotonic() >= end:
        raise TimeoutError
    return [d for d in allowed if d not in answered]


@dataclass
class Settle:
    policies: Readbacks
    drafts: Drafts
    in_flight: Callable[[float], list[str]]
    grants: Callable[[Any, list[dict]], list[str]]
    interval: float = 2.0
    deadline: float = 60.0
    max_pushes: int = 3
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    # Reads the state before a second push. The event is set once its answer is too late.
    before_repush: Callable[[str, Event], None] | None = None
    proof_wait: float = 10.0

    def _remaining(self, end: float) -> float:
        left = end - self.clock()
        if left <= 0:
            raise TimeoutError
        return left

    def _reject_pending(self, sandbox: str, record: Callable[..., Any], end: float) -> str | None:
        try:
            pending = self.drafts.pending(sandbox, timeout=self._remaining(end))
        except UNAVAILABLE as error:
            return type(error).__name__
        for chunk_id in pending:
            try:
                self.drafts.reject(sandbox, chunk_id, REJECT_REASON, timeout=self._remaining(end))
            except UNAVAILABLE as error:
                return type(error).__name__
            # A failed record must interrupt the run, even if the next read would be clean.
            record("quarantine.draft_rejected", chunk_id=chunk_id)
        return None

    def final_check(
        self, sandbox: str, rules: list[dict], floor: int = 0, *, timeout: float = 30.0
    ) -> str | None:
        """One last look right before a purge: why the helper is not settled, or None.
        No waiting and no push here; the caller holds the ledger's writer slot."""
        end = self.clock() + timeout
        try:
            if self.in_flight(self._remaining(end)):
                return "a write is in flight"
            if self.drafts.pending(sandbox, timeout=self._remaining(end)):
                return "a draft is pending"
            got = self.policies.effective(sandbox, timeout=self._remaining(end))
            self._remaining(end)
        except UNAVAILABLE as error:
            if isinstance(error, TimeoutError) or self.clock() >= end:
                return "out of time"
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

    def _read_before_repush(self, sandbox: str, end: float) -> None:
        """Give the proof a short head start. Closing the access again never waits for more."""
        if self.before_repush is None:
            return
        late = Event()

        def read() -> None:
            # Without this read the second push cannot be confirmed, so nothing is claimed.
            with suppress(Exception):
                self.before_repush(sandbox, late)

        reader = Thread(target=read, daemon=True)
        reader.start()
        reader.join(max(0.0, min(self.proof_wait, (end - self.clock()) / 2)))
        late.set()

    def _quiet(self, sandbox: str, end: float) -> bool:
        if self.drafts.pending(sandbox, timeout=self._remaining(end)):
            return False
        return not self.in_flight(self._remaining(end))

    def settle(
        self,
        sandbox: str,
        policy_path: Path,
        rules: list[dict],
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
            failure = self._reject_pending(sandbox, record, end)
            if failure:
                record("quarantine.readback_unusable", reason=failure)
                agreed = None
                pause()
                continue
            try:
                busy = self.in_flight(self._remaining(end))
                got = (
                    None if busy else self.policies.effective(sandbox, timeout=self._remaining(end))
                )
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
                if self.clock() >= end:
                    break
                try:
                    self._read_before_repush(sandbox, end)
                    # The push is always tried, even when the read used up the time.
                    version = self.policies.push(
                        sandbox, policy_path, timeout=min(max(1.0, end - self.clock()), 120.0)
                    )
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
                    quiet = self._quiet(sandbox, end)
                except UNAVAILABLE as error:
                    record("quarantine.readback_unusable", reason=type(error).__name__)
                    quiet = False
                if quiet and self.clock() < end:
                    record("quarantine.settled", version=got.version, repushes=pushes)
                    return SETTLED
            agreed = got.version
            pause()
        record("quarantine.could_not_settle", reason="out of time")
        return NOT_SETTLED


def for_gateway(
    gateway,
    policies: Readbacks,
    grants,
    gateway_log: Path,
    workspace: str = "default",
    **options,
) -> Settle:
    """The quarantine the take-back uses in production: drafts through the gateway, writes
    in flight from the guard's decision log joined to the gateway's log."""
    epoch = gateway.decisions_since
    if epoch is None:
        raise ValueError("quarantine requires a guarded gateway")
    decisions, offset = epoch
    return Settle(
        policies=policies,
        drafts=GatewayDrafts(gateway, workspace),
        in_flight=lambda timeout: writes_in_flight(decisions, gateway_log, offset, timeout=timeout),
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

    def pending(self, sandbox: str, *, timeout: float = 10.0) -> list[str]:
        from services.guard.gen import datamodel_pb2 as dm
        from services.guard.gen import openshell_pb2 as api

        request = api.GetDraftPolicyRequest(
            sandbox=sandbox,
            workspace_scope=dm.WorkspaceSelector(workspace=self.workspace),
            status_filter="pending",
        )
        with self.gateway.channel() as channel:
            chunks: Iterable = (
                self._stub(channel).GetDraftPolicy(request, timeout=min(timeout, 10.0)).chunks
            )
        return [c.id for c in chunks]

    def reject(self, sandbox: str, chunk_id: str, reason: str, *, timeout: float = 10.0) -> None:
        from services.guard.gen import datamodel_pb2 as dm
        from services.guard.gen import openshell_pb2 as api

        request = api.RejectDraftChunkRequest(
            sandbox=sandbox,
            workspace_scope=dm.WorkspaceSelector(workspace=self.workspace),
            chunk_id=chunk_id,
            reason=reason,
        )
        with self.gateway.channel() as channel:
            self._stub(channel).RejectDraftChunk(request, timeout=min(timeout, 10.0))
