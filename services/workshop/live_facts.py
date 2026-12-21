"""Read each helper's own sandbox and the guarded gateway while both still run."""

import json
import os
import stat
import time
from collections.abc import Callable
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

import grpc

from services.broker.origin import OriginAdmin
from services.broker.takeback import GatewayPolicies, HelperBinding, Observation
from services.evidence import facts
from services.evidence.collector import CONFIG, WORKER, collect, policy_hashes
from services.guard.gen import datamodel_pb2 as dm
from services.guard.gen import openshell_pb2 as api
from services.guard.gen import openshell_pb2_grpc as rpc
from services.guard.gen import sandbox_pb2 as sb


def _latest_seen(records, helper):
    """The newest time of a load, an allow or a denial already in the records, or None."""
    seen = facts.latest_load_ms(records, helper)
    if seen is None:
        return None
    for row in records:
        if row.get("origin") == "sandbox" and row["event"] in ("allow", "deny"):
            seen = max(seen, row["time_ms"], row.get("sandbox_time_ms", 0))
    return seen


def _loads(records, helper):
    return [
        row
        for row in records
        if row["layer"] == CONFIG
        and row["event"] == "LOADED"
        and row["origin"] == "sandbox"
        and row.get("helper_id", helper) == helper
    ]


def _observed(result):
    return Observation(result.status, result.evidence)


def _missing(status, error):
    return Observation(status, {"reason": "could not check", "error": type(error).__name__})


_TURN_POLL = 0.25
# The core scene harness writes this file in the room when its background download
# returned. Its verifier needs that download to end before the cut is saved.
SCENE_BACKGROUND_DONE = "core-scene-background.done"


def background_done(path: Path) -> bool:
    """True only for our own regular file at path, never a link or another user's file."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()


_NEVER_SERVED = dict(
    requests=0,
    bytes_sent=0,
    completed=0,
    closed_client=0,
    closed_server=0,
    closed_first="none",
    closed_ms=0,
)


@dataclass
class LiveFacts:
    policies: GatewayPolicies
    admin: OriginAdmin
    origin_id: str
    host: str
    size: int
    attempts: dict[str, Path]
    states: Callable[[str], dict[int, str]]
    revision: Callable[[], int]
    withdrawal_revision: Callable[[], int]
    # The first run of each picture origin that anyone saw, shared with the cards. Every
    # card reads the origin before it may ask. So a picture with no run here was never
    # served, and the first read after the take-back may set it.
    origin_runs: dict[str, str | None] = field(default_factory=dict)
    settle_seconds: float = 5
    # Bound on waiting for a cut helper to finish its turn and save its records.
    turn_wait_seconds: float = 120
    # A helper that goes on after its picture was cut must not hold up the receipt.
    stop_turn: Callable[[str], object] = lambda helper: None
    turn_grace_seconds: float = 45
    clock: Callable[[], float] = time.monotonic
    # Helpers with a proven cut of this picture, kept for a retry of the take-back.
    cuts: set[str] = field(default_factory=set)
    failed: set[int] = field(default_factory=set)
    replacements: dict[int, int] = field(default_factory=dict)
    core_scene_background: bool = False
    # Checked only in a core scene run. The wait is bounded, so a missing marker never
    # holds up the take-back; the verifier still checks the real times.
    scene_background_done: Callable[[], bool] = lambda: True
    scene_background_wait_seconds: float = 30
    # Called with the helper id and its job before the fetch replays that job. A card the
    # take-back stopped early never got a plan, and the worker asks for nothing without one.
    ensure_plan: Callable[[str, dict], object] = lambda helper, job: None
    _before: dict[str, tuple[dict, int]] = field(default_factory=dict, init=False)
    _closed: dict[str, dict] = field(default_factory=dict, init=False)
    _grace_ends: float | None = field(default=None, init=False)
    _scene_wait_ends: float | None = field(default=None, init=False)

    @property
    def gateway(self):
        return self.policies.gateway

    @contextmanager
    def _sandbox_snapshot(self, helper):
        # The gateway copies these logs into its evidence folder only at stop().
        # Join live files to a fresh snapshot without changing the original attempt.
        gw = self.gateway
        attempt = self.attempts[helper.helper_id]
        logs = gw.run("logs", "-n", "2000", helper.sandbox, timeout=30).stdout
        events = gw.supervisor_ocsf_events(helper.sandbox)
        if not events or not logs.strip():
            raise ValueError("Missing sandbox evidence")
        with TemporaryDirectory(dir=attempt) as folder:
            root = Path(folder)
            (root / "ocsf-events.json").write_text(json.dumps(events))
            # The CLI mixes unrelated diagnostics with its OCSF channel.
            channel = [line for line in logs.split("\n") if "[OCSF" in line]
            if not channel:
                raise ValueError("Missing OCSF log")
            (root / "sandbox-logs.txt").write_text("\n".join(channel))
            yield root

    def _records(self, helper, decisions=b""):
        attempt = self.attempts[helper.helper_id]
        with self._sandbox_snapshot(helper) as root:
            for name in (
                "job.json",
                "summary.json",
                "approvals.jsonl",
                "transcript.jsonl",
                "intake-cards.json",
                "origin-counters.json",
                "log-settle.json",
            ):
                (root / name).symlink_to((attempt / name).absolute())
            for name in ("gateway.log", "gateway-ocsf.jsonl", "guard.log"):
                (root / name).symlink_to((self.gateway.state / name).absolute())
            (root / "decisions.jsonl").write_bytes(decisions)
            records = collect(root, root)
        job = records[0]
        # collect() can return a gap for a missing or unreadable summary.
        (summary,) = [r for r in records if r["source"] == "summary.json"]
        if (
            job["event"] != "job"
            or job.get("helper_id") != helper.helper_id
            or job["picture_path"] != "/p/" + self.origin_id
            or summary["event"] != "ledger"
            or summary.get("job_id") != job["job_id"]
            or summary.get("sandbox") != helper.sandbox
        ):
            raise ValueError("Missing picture job")
        return records

    def _report(self):
        report = self.admin.counters(self.origin_id)
        run = report.get("run")
        if not run or self.origin_runs.setdefault(self.origin_id, run) != run:
            raise ValueError("The picture origin restarted")
        return report

    def _row(self, helper, report):
        row = report["helpers"].get(helper.helper_id)
        # The origin makes a row for the first picture request it serves. No row means no
        # request, unless it folded some names together and could have hidden this one.
        if row is None and type(report["folded_ids"]) is int and report["folded_ids"] == 0:
            return dict(_NEVER_SERVED)
        return dict(row)

    def before_push(
        self, helper: HelperBinding, *, repush=False, late: Event | None = None
    ) -> None:
        if not repush and helper.sandbox in self.policies.submitted:
            return
        previous = self._before.pop(helper.sandbox, None)
        if repush:
            self.cuts.discard(helper.helper_id)
        try:
            report = self._report()
            before = self._row(helper, report)
            closed = self._row(helper, report["at_takeback"])
            if repush and (previous is None or closed != self._closed[helper.sandbox]):
                return
            self._closed[helper.sandbox] = closed
            with self._sandbox_snapshot(helper) as root:
                records = collect(root)
            prior = facts.latest_load_ms(records, helper.helper_id)
            if prior is None or not any(
                row.get("sandbox_message", "").startswith("Acknowledged initial policy revision")
                for row in _loads(records, helper.helper_id)
            ):
                return
            if repush:
                # A delayed first load must never count as the new one.
                self._load_hash(helper, records, previous[1])
            # A new load must postdate even the latest denial or closure already seen.
            for row in records:
                if row.get("origin") == "sandbox" and row["event"] in ("allow", "deny"):
                    prior = max(prior, row["time_ms"], row.get("sandbox_time_ms", 0))
            # A read that outlived its time may already show the second push.
            if late is None or not late.is_set():
                self._before[helper.sandbox] = before, prior
        except Exception:
            # Do not block the withdrawal. The missing baseline prevents confirmation.
            return

    def _load_hash(self, helper, records, prior):
        _, prefix = self.policies.submitted[helper.sandbox]
        loads = _loads(records, helper.helper_id)
        starts = [min(row["time_ms"], row.get("sandbox_time_ms", row["time_ms"])) for row in loads]
        if helper.sandbox in self.policies.unchanged:
            # No load followed the push. Name the newest one; the facts check it is in force.
            newest = max(starts, default=None)
            rows = [row for row, start in zip(loads, starts, strict=True) if start == newest]
        else:
            rows = [row for row, start in zip(loads, starts, strict=True) if start > prior]
        matches = [tag for row in rows for tag in set(policy_hashes(row)) if tag.startswith(prefix)]
        if len(matches) != 1:
            raise ValueError("Missing or ambiguous load")
        return matches[0]

    def _picture(self, helper, records):
        before, prior = self._before[helper.sandbox]
        return dict(
            helper_id=helper.helper_id,
            host=self.host,
            loaded_hash=self._load_hash(helper, records, prior),
            prior_load_ms=prior,
            before=before,
            after=self._row(helper, self._report()),
            **({"unchanged": True} if helper.sandbox in self.policies.unchanged else {}),
        )

    def _stop_unfinished(self):
        # The next helpers are checked later, but their time is up as well.
        for helper_id, attempt in self.attempts.items():
            if not (attempt / "summary.json").is_file():
                with suppress(Exception):
                    self.stop_turn(helper_id)

    def _wait_for_scene_background(self):
        # All helpers share one deadline, like the turn grace, so a missing marker costs the
        # whole take-back at most scene_background_wait_seconds.
        if self._scene_wait_ends is None:
            self._scene_wait_ends = self.clock() + self.scene_background_wait_seconds
        while not self.scene_background_done():
            left = self._scene_wait_ends - self.clock()
            if left <= 0:
                return
            time.sleep(min(_TURN_POLL, left))

    def cut(self, helper: HelperBinding) -> Observation:
        try:
            # The turn and the gateway logs share the same settling window.
            # Do not start another gateway read if the turn missed that deadline.
            time.sleep(self.settle_seconds)
            if self.core_scene_background:
                self._wait_for_scene_background()
            attempt = self.attempts[helper.helper_id]
            names = ("job.json", "summary.json", "log-settle.json")
            # A mid-run take-back cuts the helper inside its turn; its records appear only
            # once it has replied. Wait for them in short steps, never past turn_wait_seconds.
            # All helpers lost the picture together, so they share one grace period.
            if self._grace_ends is None:
                self._grace_ends = self.clock() + self.turn_grace_seconds
            waited = 0.0
            stopped = False
            while not all((attempt / name).is_file() for name in names):
                if waited >= self.turn_wait_seconds:
                    raise ValueError("Missing picture job")
                if not stopped and self.clock() >= self._grace_ends:
                    stopped = True
                    self._stop_unfinished()
                time.sleep(_TURN_POLL)
                waited += _TURN_POLL
            records = self._records(helper)
            picture = self._picture(helper, records)
            # Served counters need their allow line in the settled log. A helper that was never
            # served needs none, only a log that was read.
            (count,) = [row.get("allow_lines") for row in records if row["event"] == "log_settle"]
            least = 1 if picture["before"]["requests"] else 0
            if type(count) is not int or count < least:
                return Observation("not_cut", {"reason": "no settled picture log"})
            # The origin stops serving before the new policy loads. A download that ends in
            # between was neither cut nor absent, and the helper now has the whole picture.
            closed = self._closed[helper.sandbox]
            reason = None
            if picture["before"]["completed"] != closed["completed"]:
                reason = "a download finished after the take-back"
            elif (
                facts.open_count(picture["before"]) != facts.open_count(closed)
                and helper.helper_id not in self.cuts
            ):
                reason = "a download ended before the new policy loaded"
            if reason:
                return Observation("not_cut", picture | dict(reason=reason, at_takeback=closed))
            result = facts.cut(records, size=self.size, **picture)
            if self.core_scene_background:
                result.evidence["core_scene_background"] = True
            if result.status == "cut":
                self.cuts.add(helper.helper_id)
            return _observed(result)
        except Exception as error:
            return _missing("not_cut", error)

    def _refetch(self, helper):
        job = json.loads((self.attempts[helper.helper_id] / "job.json").read_bytes())
        if job["helper_id"] != helper.helper_id or job["picture_path"] != "/p/" + self.origin_id:
            raise ValueError("Wrong picture job")
        # The denial proof is the request OpenShell refused. Since the take-back policy
        # opens the tunnel and denies the GET, the worker must have its plan to send one.
        self.ensure_plan(helper.helper_id, job)
        # Reuse the registered plan and the same sealed worker. Its exit code
        # alone proves nothing about which layer denied the request.
        self.gateway.exec(helper.sandbox, WORKER, job["job_id"], job["recipe_id"], timeout=120)

    def _regrant(self, helper):
        gw = self.gateway
        if not gw.guard_alive():
            raise RuntimeError("Guard unavailable")
        query = api.UpdateConfigRequest(
            sandbox=helper.sandbox,
            workspace_scope=dm.WorkspaceSelector(workspace=self.policies.workspace),
        )
        add = query.merge_operations.add().add_rule
        add.rule_name = add.rule.name = "picture"
        add.rule.binaries.add(path=WORKER)
        endpoint = add.rule.endpoints.add(
            host=self.host,
            port=443,
            protocol="rest",
            enforcement=sb.NETWORK_ENFORCEMENT_MODE_ENFORCE,
        )
        endpoint.rules.add().allow.CopyFrom(sb.L7Allow(method="GET", path="/p/" + self.origin_id))
        # The guard does not log the sandbox. Isolate this synchronous write by
        # file offset, and refuse an ambiguous interval or an unrelated denial.
        path, _ = gw.decisions_since
        with gw.channel() as channel, path.open("rb") as stream:
            stub = rpc.OpenShellStub(channel)
            stream.seek(0, 2)
            try:
                stub.UpdateConfig(query, timeout=20)
                refused = False
            except grpc.RpcError as exc:
                if exc.code() != grpc.StatusCode.PERMISSION_DENIED:
                    raise
                refused = True
            delta = stream.read()
        (line,) = delta.splitlines()
        row = json.loads(line)
        if (
            row["binding_id"] != "validate-UpdateConfig"
            or row["ledger_revision"] != self.revision()
            or row["decision"] != ("deny" if refused else "allow")
            or (refused and row["matched_rule_id"] != f"p-{self.withdrawal_revision()}")
        ):
            raise ValueError("Unrelated decision")
        if not refused:
            self._refetch(helper)
        time.sleep(self.settle_seconds)
        records = self._records(helper, delta)
        (decision,) = [r for r in records if r["source"] == "decisions.jsonl:1"]
        # Only this decision was read. Include its millisecond in the open interval.
        return _observed(
            facts.regrant(
                records, sandbox=helper.sandbox, host=self.host, since_ms=decision["time_ms"] - 1
            )
        )

    def denial(self, helper: HelperBinding) -> tuple[Observation, Observation]:
        try:
            # A kept policy has no load that marks the take-back. Read what is visible now,
            # so an answer already in the logs cannot stand for the fetch below.
            kept = helper.sandbox in self.policies.unchanged
            seen = _latest_seen(self._records(helper), helper.helper_id) if kept else None
            if kept and seen is None:
                raise ValueError("No records before the fetch")
            self._refetch(helper)
            time.sleep(self.settle_seconds)
            records = self._records(helper)
            # The take-back boundary stays as it was: an allow or a load after it still counts.
            picture = self._picture(helper, records)
            if kept:
                picture["answer_after_ms"] = max(picture["prior_load_ms"], seen)
            fetch = _observed(facts.fetch(records, path="/p/" + self.origin_id, **picture))
        except Exception as error:
            fetch = _missing("could_not_check", error)
        try:
            grant = self._regrant(helper)
        except Exception as error:
            grant = _missing("could_not_check", error)
        return fetch, grant

    def rebuild(self, helper: HelperBinding) -> Observation:
        try:
            states = self.states(helper.helper_id)
            records = self._records(helper)
            (summary,) = [row for row in records if row["source"] == "summary.json"]
            if not isinstance(summary.get("errors"), list):
                raise ValueError("Missing attempt outcome")
            failed = self.failed.intersection(states)
            if summary["errors"]:
                failed.add(summary["ledger_version"])
            result = facts.rebuild(states)
            if not failed:
                return _observed(result)

            # release_state follows the replacement chain. Never label its failed
            # starting version as rebuilt, even when the clean send passed.
            verified = [self.replacements[v] for v in sorted(failed) if v in self.replacements]
            evidence = dict(failed_originals=sorted(failed), verified_replacements=verified)
            if result.status != "rebuilt" or any(
                states.get(v) != "rebuilt" or v not in self.replacements for v in failed
            ):
                return Observation("not_rebuilt", evidence)
            return Observation("replacement_verified", evidence)
        except Exception as error:
            return _missing("not_rebuilt", error)
