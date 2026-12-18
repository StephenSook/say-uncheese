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

Every step appends one event to `events.jsonl`; `check_order` checks the order from those
events, so the receipt and the tests read the same record.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from services.guard import matching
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
CONFIRMED = {"download.cut", "fetch.denied", "regrant.refused", "card.rebuilt"}
FACT_KINDS = {"download", "fetch", "regrant", "card"}
STARTS = ("takeback.committed", "takeback.resumed")
DELETIONS = ("picture.purged", "sandbox.destroyed")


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
    """Fact kinds each helper has, counting only facts after one of its policy loads."""
    loaded: set[str] = set()
    kinds: dict[str, set[str]] = {}
    for e in events:
        helper, name = e.get("helper"), e["event"]
        if helper is None:
            continue
        if name == "policy.loaded":
            loaded.add(helper)
        elif name.split(".")[0] in FACT_KINDS and helper in loaded:
            kinds.setdefault(helper, set()).add(name.split(".")[0])
    return kinds


def check_order(events: list[dict], helper_ids: list[str]) -> list[str]:
    """Problems with the causal order of a take-back's events; empty means it held.

    A retry after a crash appends to the same record, so the rule for a deletion is
    that every helper already had all of its facts at that point, not that no fact
    comes after it.
    """
    names = [e["event"] for e in events]
    problems: list[str] = []
    if not names or names[0] not in STARTS:
        problems.append("takeback.committed (or takeback.resumed) must come first")
    if names and names[-1] != "receipt.ready":
        problems.append("receipt.ready must come last")
    loaded: set[str] = set()
    for e in events:
        helper, name = e.get("helper"), e["event"]
        if helper is None:
            continue
        if name == "policy.loaded":
            loaded.add(helper)
        elif name.split(".")[0] in FACT_KINDS and helper not in loaded:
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


@dataclass
class TakeBack:
    ledger: Any
    picture: Picture
    policies: Policies
    facts: Facts
    guard_alive: Callable[[], bool]
    evidence: Path

    def __post_init__(self) -> None:
        self.evidence = Path(self.evidence)
        self.events: list[dict] = []
        self.revision: int | None = None

    # -- the event record ---------------------------------------------------------
    def _event(self, name: str, **fields) -> dict:
        row = {
            "event": name,
            "revision": self.revision,
            "time": datetime.now(UTC).isoformat(),
            **fields,
        }
        self.events.append(row)
        self.evidence.mkdir(parents=True, exist_ok=True)
        with (self.evidence / "events.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, default=str) + "\n")
        return row

    def _fact(self, kind: str, helper: HelperBinding, obs: Observation) -> str:
        names = FACT_EVENTS[kind]
        if not isinstance(obs, Observation) or obs.status not in names:
            raise ValueError(f"unknown {kind} observation: {getattr(obs, 'status', obs)!r}")
        name = names[obs.status]
        self._event(name, helper=helper.helper_id, **obs.evidence)
        return name

    # -- steps -------------------------------------------------------------------
    def _saved(self, revision: int) -> list[dict]:
        """This withdrawal's events from earlier attempts (a retry appends to them)."""
        path = self.evidence / "events.jsonl"
        if not path.exists():
            return []
        rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x]
        return [r for r in rows if r.get("revision") == revision]

    def commit(self, asset_id: str, origin_id: str, rule: dict):
        """Withdraw in the ledger, then close the origin to new requests.

        `asset_id` is the picture's SHA-256 (the ledger key); `origin_id` its origin id.
        Returns the ledger result and one of: "fresh" (this call withdrew), "resumed"
        (the ledger already had this withdrawal but no attempt finished complete, so
        the steps run again), "done" (an earlier attempt's receipt was complete).
        """
        before = self.ledger.revision
        result = self.ledger.take_back(asset_id, rule=rule)
        # A repeat returns the earlier withdrawal's revision, which is never above `before`.
        fresh = result.revision > before
        self.revision = result.revision
        self.events = [] if fresh else self._saved(result.revision)
        done = any(
            e["event"] == "receipt.ready" and e.get("status") == "complete" for e in self.events
        )
        if done:
            return result, "done"
        self._event(
            "takeback.committed" if fresh else "takeback.resumed",
            asset_id=asset_id,
            superseded=result.superseded,
            replacements=result.replacements,
        )
        # Idempotent at the origin. A crash may have landed between the ledger commit
        # and this call, so a resumed take-back closes the origin again.
        self.picture.takeback(origin_id)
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
        problems = [
            p
            for p in check_order(self.events + [{"event": "receipt.ready"}], self._ids(helpers))
            if "receipt.ready" not in p
        ]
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
        result, state = self.commit(asset_id, origin_id, rule)
        if state == "done":
            row = self._event("takeback.repeat", asset_id=asset_id)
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
        self._event(
            "receipt.ready",
            asset_id=asset_id,
            status="complete" if complete else "incomplete",
            facts=facts,
        )
        return Report(
            asset_id,
            True,
            "complete" if complete else "incomplete",
            result.revision,
            result.superseded,
            result.replacements,
            self.events,
        )


def still_granted(policy, rule: dict) -> list[str]:
    """Names of policy rules that would still allow the withdrawn request.

    An endpoint the guard's matcher cannot inspect counts as still allowing it: the
    readback has to prove the picture is gone, not fail to find it.
    """
    withdrawn = Rule(rule["host"], int(rule["port"]), rule["method"], rule["path"])
    names = []
    for name, entry in policy.network_policies.items():
        for endpoint in entry.endpoints:
            try:
                hit = matching.matches(endpoint, withdrawn)
            except matching.CannotInspect:
                hit = True
            if hit:
                names.append(name)
                break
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
        loaded = re.search(r"Policy version (\d+) loaded", out.stdout + out.stderr)
        if not loaded:
            raise subprocess.CalledProcessError(
                out.returncode, "openshell policy set", "no 'loaded' confirmation"
            )
        return int(loaded[1])

    def effective(self, sandbox: str):
        from services.guard.gen import datamodel_pb2 as dm
        from services.guard.gen import openshell_pb2_grpc as rpc
        from services.guard.gen import sandbox_pb2 as sb

        query = sb.GetSandboxConfigRequest(
            name=sandbox, workspace_scope=dm.WorkspaceSelector(workspace=self.workspace)
        )
        with self.gateway.channel() as channel:
            got = rpc.OpenShellStub(channel).GetSandboxConfig(query, timeout=20)
        return got.version, got.policy
