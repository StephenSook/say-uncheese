"""Run one card job through one real AI helper (plan task LP13).

The broker never hands a helper the picture. For one job it:
1. warms the helper's session, so OpenClaw creates the session's OpenShell sandbox, and
   reads that sandbox's nodename itself through the gateway (never from the model);
2. queues the card in the ledger against the person's active grant, then registers the
   job with the card intake, bound to that sandbox;
3. runs the helper's card turn while an ApprovalWatcher shows each draft for the job's
   own picture path to a decider (the person; tests pass a labelled fixture) and approves
   at most one that the decider accepted, through the Approver's provenance and prover
   checks;
4. reads the card back from the intake, records its digest in the ledger, and keeps every
   artifact of the attempt (both turns, each approval decision, the sandbox log, the
   supervisor's OCSF events and the origin's counters) in its own attempt folder.

Facts about the result come from the services that produced them (intake, ledger,
gateway logs, origin counters), never from the helper's reply.
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

from services.broker.gateway import GatewayError
from services.broker.grants import PICTURE_PATH, Approved, Refused
from services.broker.openclaw_profile import ProfileError
from services.broker.origin import OriginError
from services.model_proxy import ModelProxy
from services.renderer_py.render import CARDS

JOB = re.compile(r"[a-z0-9][a-z0-9-]{2,62}")
HELPER = re.compile(r"[A-Za-z0-9_-]{1,64}")
ASSET = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
SESSION = re.compile(r"agent:main:[A-Za-z0-9_-]{1,64}")
NODENAME = re.compile(r"[0-9a-f]{12}")
DIGEST = re.compile(r"[0-9a-f]{64}")

WARM_MESSAGE = "Use exec to run `uname -n`. Reply with only its output."
RECIPIENTS = {
    "globe-v1": "a neighbour who just moved in",
    "foil-v1": "an old friend who lives far away",
    "post-v1": "the person who brings the mail every day",
}

GREETING_SECONDS = 60  # A short limit: an unused room has 300 seconds to start.


def greeting_message(template: str) -> str:
    return (
        "Use the write-greeting skill. Write one original line for the front of a Christmas "
        f"card to {RECIPIENTS[template]}. Check it with the skill's command. If it prints FIX, "
        "correct the line and check again. Make at most three checks. When it prints "
        "GREETING_OK, reply with GREETING: and the line. If no line passes, reply NO_GREETING."
    )


class RunError(RuntimeError):
    pass


def _failure(exc: Exception) -> str:
    """Private attempt evidence. This text is never shown to a visitor."""
    name = type(exc).__name__
    if isinstance(exc, (ProfileError, RunError, GatewayError, OriginError)):
        return f"{name}: {exc}"
    if isinstance(exc, subprocess.CalledProcessError):
        text = exc.stderr or ""
        if isinstance(text, bytes):
            text = text.decode(errors="replace")
        return f"{name}: exit {exc.returncode}: {text.strip()[-400:]}"
    return name


def _stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")


@dataclass(frozen=True)
class CardJob:
    job_id: str
    helper_id: str
    session_key: str
    asset_id: str
    asset_sha256: str
    recipe_id: str

    def __post_init__(self) -> None:
        checks = (
            ("job_id", JOB),
            ("helper_id", HELPER),
            ("session_key", SESSION),
            ("asset_id", ASSET),
            ("asset_sha256", DIGEST),
        )
        for name, pattern in checks:
            value = getattr(self, name)
            if not isinstance(value, str) or not pattern.fullmatch(value):
                raise ValueError(f"Invalid {name}.")
        if self.recipe_id not in CARDS:
            raise ValueError(f"Use a photo recipe: {', '.join(CARDS)}.")

    @property
    def picture_path(self) -> str:
        return f"/p/{self.asset_id}"

    def message(self) -> str:
        return (
            f"Make one card. Job id: {self.job_id}. Recipe: {self.recipe_id}. "
            "Use the make-card skill. If it prints NO_ACCESS, use the "
            f"openshell-request-access skill once with --path {self.picture_path}, wait "
            "for its answer, and run make-card once more only if it prints "
            "APPROVED_AND_RELOADED. If it prints PICTURE_GONE or CUT, the person took the "
            "picture back: run nothing else. Reply with the last status word only."
        )


class Attempt:
    """One folder per attempt; nothing in it is ever overwritten."""

    def __init__(self, root: Path, job_id: str, stamp: str | None = None):
        self.path = Path(root) / f"{stamp or _stamp()}-{job_id}"
        self.path.mkdir(parents=True, exist_ok=False, mode=0o700)

    def save(self, name: str, data: Any) -> Path:
        target = self.path / name
        text = data if isinstance(data, str) else json.dumps(data, indent=2, default=str)
        with target.open("x", encoding="utf-8") as f:
            f.write(text if text.endswith("\n") else text + "\n")
        return target


def turn_record(out) -> dict:
    """Keep a turn's full output; parse the reply text when the CLI printed JSON."""
    record = {"returncode": out.returncode, "stdout": out.stdout, "stderr": out.stderr}
    try:
        parsed = json.loads(out.stdout)
    except (TypeError, ValueError):
        parsed = None
    if isinstance(parsed, dict):
        payloads = parsed.get("payloads")
        if not isinstance(payloads, list):
            payloads = []
        record["reply"] = "\n".join(
            p["text"] for p in payloads if isinstance(p, dict) and isinstance(p.get("text"), str)
        )
        record["meta"] = parsed.get("meta")
    return record


def session_ids(*turns: dict) -> list[str]:
    """Distinct OpenClaw session ids the turns report, in order."""
    ids: list[str] = []
    for turn in turns:
        meta = turn.get("meta") if isinstance(turn.get("meta"), dict) else {}
        agent = meta.get("agentMeta") if isinstance(meta.get("agentMeta"), dict) else {}
        sid = agent.get("sessionId")
        if isinstance(sid, str) and sid and sid not in ids:
            ids.append(sid)
    return ids


def picture_allow_lines(log_text: str, host: str, path: str) -> list[str]:
    """OpenShell's own ALLOWED lines for exactly this picture URL (port 443 is implicit)."""
    url = re.escape(f"https://{host}{path}")
    pattern = re.compile(rf"HTTP:GET .*ALLOWED GET {url}(?:\s|$)")
    return [line for line in log_text.splitlines() if pattern.search(line)]


@dataclass(frozen=True)
class Decision:
    """A decision on one shown draft, and who made it.

    `by` names the decider in the evidence: `person:<who>` for a human, or
    `test-fixture:<name>` for a test that stands in for one.
    """

    approve: bool
    by: str

    def __post_init__(self) -> None:
        if type(self.approve) is not bool:
            raise TypeError("A decision is True or False.")
        if not isinstance(self.by, str) or not self.by.strip():
            raise ValueError("A decision must name who decided.")


class ApprovalWatcher:
    """Approve at most one draft for one sandbox: the job's own picture path.

    Nothing is approved by default. Each draft for the job's path is shown to `decide`,
    which returns a Decision; only an accepted draft goes to the Approver, bound to the
    digest that was shown. A declined draft is never approved or shown again. An accepted
    draft whose approval the gateway refuses is retried without asking again, until its
    digest changes. Nothing is approved once stop() has begun, even if the decider answers
    late. Every decision is appended to a JSONL log with who made it and the digest shown.
    The review token is never logged.
    """

    def __init__(
        self,
        approver,
        sandbox: str,
        picture_path: str,
        log_path: Path,
        *,
        decide: Callable[[Any], Decision],
        interval: float = 1.0,
    ):
        if not PICTURE_PATH.fullmatch(picture_path):
            raise ValueError("Invalid picture_path.")
        if not callable(decide):
            raise TypeError("decide must be callable.")
        self.approver = approver
        self.sandbox = sandbox
        self.picture_path = picture_path
        self.log_path = Path(log_path)
        self.decide = decide
        self.interval = interval
        self.approved: Approved | None = None
        self._declined: set[str] = set()
        self._accepted: dict[str, tuple[str, str]] = {}  # chunk id -> (digest, decided by)
        self._gate = threading.Lock()  # stop() cannot pass an approval in flight
        self._polling = threading.Lock()  # one poll at a time: decisions cannot interleave
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="approval-watcher", daemon=True)

    def _log(self, event: str, **fields) -> None:
        row = {"time": datetime.now(UTC).isoformat(), "event": event, **fields}
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, default=str) + "\n")

    def poll_once(self) -> Approved | None:
        with self._polling:
            return self._poll()

    def _poll(self) -> Approved | None:
        shown = self.approver.pending(self.sandbox)
        if isinstance(shown, Refused):
            self._log("pending_refused", refusal=asdict(shown))
            return None
        for draft in shown:
            ids = {
                "chunk_id": draft.chunk_id,
                "path": draft.path,
                "shown_sha256": draft.shown_sha256,
            }
            if draft.chunk_id in self._declined:
                continue
            if draft.refusal is not None:
                self._log("draft_refused", **ids, refusal=asdict(draft.refusal))
                continue
            if draft.path != self.picture_path:
                self._log("draft_other_path", **ids)
                continue
            accepted = self._accepted.get(draft.chunk_id)
            if accepted and accepted[0] == draft.shown_sha256:
                by = accepted[1]  # already accepted as shown: retry without asking again
            else:
                self._accepted.pop(draft.chunk_id, None)  # a new digest needs a new answer
                decision = self.decide(draft)
                if not isinstance(decision, Decision):
                    raise TypeError("decide must return a Decision.")
                if not decision.approve:
                    self._declined.add(draft.chunk_id)
                    self._log("declined", **ids, decided_by=decision.by)
                    continue
                by = decision.by
                self._accepted[draft.chunk_id] = (draft.shown_sha256, by)
            with self._gate:
                if self._stop.is_set():
                    self._log("decision_after_stop", **ids, decided_by=by)
                    return None
                result = self.approver.approve(
                    self.sandbox, draft.chunk_id, draft.shown_sha256, self.picture_path
                )
            if isinstance(result, Approved):
                self._log("approved", **ids, decided_by=by, policy_version=result.policy_version)
                return result
            self._log("approve_refused", **ids, decided_by=by, refusal=asdict(result))
        return None

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                result = self.poll_once()
            except Exception as exc:  # noqa: BLE001 - one bad poll must not end the watch
                self._log("poll_error", error=type(exc).__name__)
                result = None
            if result is not None:
                self.approved = result
                return
            self._stop.wait(self.interval)

    def start(self) -> None:
        self._log("start", sandbox=self.sandbox, picture_path=self.picture_path)
        self._thread.start()

    def stop(self, timeout: float = 30.0) -> None:
        with self._gate:  # waits for an approval already in flight, then blocks new ones
            self._stop.set()
        self._thread.join(timeout)
        if self._thread.is_alive():
            raise RunError("approval watcher did not stop")
        self._log("stop", approved=self.approved is not None)


@dataclass
class CardResult:
    job_id: str
    attempt: str
    sandbox: str
    nodename: str
    reply: str
    approved: bool
    policy_version: int | None
    cards: list[dict]
    card_sha256: str | None
    ledger_version: int
    ledger_digest_matches: bool
    picture_allow_lines: int
    origin: dict
    errors: list[str] = field(default_factory=list)
    requests_before: int = 0
    picture_bytes_received: int | None = None
    picture_bytes_declared: int | None = None


# Run inside the sandbox. Only read a small regular file, never a link or pipe.
_CLEAR_STATE = """
import pathlib, sys
pathlib.Path(sys.argv[1]).unlink(missing_ok=True)
"""
_READ_STATE = """
import os, stat, sys
fd = os.open(sys.argv[1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
info = os.fstat(fd)
if stat.S_ISREG(info.st_mode) and info.st_size <= 128:
    sys.stdout.buffer.write(os.read(fd, 128))
"""


def _picture_counts(text: str | None) -> tuple[int | None, int | None]:
    try:
        row = json.loads(text or "")
        received, declared = row["picture_bytes_received"], row["picture_bytes_declared"]
    except (ValueError, TypeError, KeyError):
        return None, None
    if (
        type(received) is int
        and type(declared) is int
        and declared > 0
        and 0 <= received <= declared + 1
    ):
        return received, declared
    return None, None


@dataclass
class HelperRunner:
    """Wire one helper profile to the services that make and record a card."""

    profile: Any
    gateway: Any
    intake: Any
    ledger: Any
    approver: Any
    counters: Callable[[str], dict]
    picture_host: str
    evidence_root: Path
    decide: Callable[[Any], Decision]
    turn_timeout: int = 600
    approve_interval: float = 1.0
    # The gateway's copy of the sandbox log lags the sandbox by a moment. When a card came
    # back, keep reading (bounded) until the picture's allow line has arrived.
    log_settle: float = 20.0
    log_poll: float = 1.0
    model_proxy: ModelProxy | None = None
    # A stopped turn cannot name its session. It is the one this helper started with.
    warm_turn: dict = field(default_factory=dict)

    def _turn(self, attempt: Attempt, session: str, message: str, timeout: int | None = None):
        timeout = timeout or self.turn_timeout
        if self.model_proxy is None:
            return self.profile.agent_turn(session, message, timeout)
        record = attempt.path / "model-requests.jsonl"
        with self.model_proxy.record_attempt(self.profile.name, record):
            return self.profile.agent_turn(session, message, timeout)

    def sandbox_of(self, session_key: str) -> str:
        names = self.profile.sandboxes().get(session_key, [])
        if len(names) != 1:
            raise RunError(f"expected one sandbox for {session_key}, found {len(names)}")
        return names[0]

    def nodename(self, sandbox: str) -> str:
        out = self.gateway.exec(sandbox, "uname", "-n")
        name = (out.stdout or "").strip()
        if out.returncode:
            raise RunError(f"nodename failed (exit {out.returncode}): {out.stderr.strip()[-400:]}")
        if not NODENAME.fullmatch(name):
            raise RunError(f"could not read the nodename of {sandbox}")
        return name

    def warm(self, session_key: str, attempt: Attempt) -> tuple[str, str, dict]:
        out = self._turn(attempt, session_key, WARM_MESSAGE)
        turn = turn_record(out)
        attempt.save("turn-warm.json", turn)
        if out.returncode:
            raise ProfileError.from_cli("warm agent", out)
        sandbox = self.sandbox_of(session_key)
        if sandbox not in self.gateway.sandboxes:
            self.gateway.sandboxes.append(sandbox)
        return sandbox, self.nodename(sandbox), turn

    def greet(self, session_key: str, attempt: Attempt, template: str) -> str | None:
        """Ask for one greeting. Return the helper's line unchecked, or None."""
        out = self._turn(attempt, session_key, greeting_message(template), GREETING_SECONDS)
        turn = turn_record(out)
        attempt.save("turn-greeting.json", turn)
        found = re.findall(r"(?m)^GREETING:(.*)$", turn.get("reply") or "")
        return found[0].strip() if out.returncode == 0 and len(found) == 1 else None

    def save_transcript(self, attempt: Attempt, *turns: dict) -> None:
        """Keep the agent's own tool calls; a read failure is recorded, never raised."""
        read = getattr(self.profile, "transcript", None)
        if read is None:
            return
        rows: list[dict] = []
        for sid in session_ids(*turns):
            try:
                rows.extend(read(sid))
            except Exception as exc:  # noqa: BLE001 - evidence capture must not end the run
                rows.append({"session_id": sid, "transcript_error": f"{type(exc).__name__}: {exc}"})
        attempt.save("transcript.jsonl", "".join(json.dumps(r, default=str) + "\n" for r in rows))

    def settled_logs(self, sandbox: str, picture_path: str, wait: bool) -> tuple[str, dict]:
        """Read the sandbox log, waiting up to log_settle (plus one read) for the allow line."""
        deadline = time.monotonic() + (self.log_settle if wait else 0.0)
        reads = 0
        while True:
            logs = self.gateway.logs(sandbox)
            reads += 1
            allows = picture_allow_lines(logs, self.picture_host, picture_path)
            if allows or time.monotonic() >= deadline:
                return logs, {"waited": wait, "reads": reads, "allow_lines": len(allows)}
            time.sleep(self.log_poll)

    def _ledger_digest(self, version: int, card: dict, errors: list[str]) -> bool:
        data = Path(card["path"]).read_bytes()
        if sha256(data).hexdigest() != card["card_sha256"]:
            errors.append("intake card bytes do not match the intake digest")
            return False
        self.ledger.render(version, lambda _inputs: data)
        return self.ledger.version_digest(version) == card["card_sha256"]

    def _worker_state(self, sandbox: str, job: CardJob, *, clear: bool = False) -> str | None:
        """Use OpenClaw's workspace mirror. Scripted profiles have only the sandbox."""
        name = f"say-uncheese-{job.job_id}.json"
        profile_dir = getattr(self.profile, "dir", None)
        try:
            if profile_dir is not None:
                # Open the workspace once without following a link, then work relative to
                # that descriptor, so a link swapped in after any check is never followed.
                flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                wfd = os.open(profile_dir / "workspace", flags)
                try:
                    if os.fstat(wfd).st_uid != os.getuid():
                        return None
                    if clear:
                        try:
                            os.unlink(name, dir_fd=wfd)
                        except FileNotFoundError:
                            pass
                        return ""
                    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=wfd)
                    with os.fdopen(fd, "rb") as file:
                        info = os.fstat(fd)
                        if stat.S_ISREG(info.st_mode) and info.st_size <= 128:
                            return file.read(128).decode()
                        return None
                finally:
                    os.close(wfd)
            script = _CLEAR_STATE if clear else _READ_STATE
            path = f"/sandbox/workspace/{name}"
            out = self.gateway.exec(sandbox, "python3", "-I", "-B", "-c", script, path, timeout=10)
        except (OSError, subprocess.SubprocessError, GatewayError, UnicodeError):
            return None
        return out.stdout if out.returncode == 0 else None

    def make_card(
        self,
        job: CardJob,
        *,
        stamp: str | None = None,
        prepared: tuple[int, str, str] | None = None,
    ) -> CardResult:
        """A workshop owns the prepared version, its warm binding and the final render."""
        attempt = Attempt(self.evidence_root, job.job_id, stamp)
        warm_turn = {}
        turn = {}
        watcher = None
        binding = None
        cleared = False
        before = 0
        errors = []
        try:
            if prepared is None:
                sandbox, node, warm_turn = self.warm(job.session_key, attempt)
                version = self.ledger.queue(job.job_id, [job.asset_sha256], self.ledger.revision)
                binding = version, sandbox, node
            else:
                before = origin_requests(self.counters(job.asset_id), [job.helper_id])
                binding = prepared
            version, sandbox, node = binding
            if prepared is not None and (
                self.sandbox_of(job.session_key) != sandbox
                or self.nodename(sandbox) != node
                or self.ledger.manifest(version) != (job.asset_sha256,)
                or not any(
                    j.version == version and j.card == job.recipe_id for j in self.ledger.pending()
                )
            ):
                raise RunError("The workshop job or its sandbox changed.")
            # Both helpers for this design must use the line saved before consent.
            greeting = None
            if prepared is not None:
                saved = self.ledger.pinned_recipe(job.recipe_id, job.asset_sha256)
                if saved is not None:
                    greeting = json.loads(saved)["greeting"]
            self.intake.register(
                job.job_id,
                job.helper_id,
                job.picture_path,
                [job.recipe_id],
                node,
                greeting=greeting,
            )
            # Never attribute a previous attempt's file to a turn that read no body.
            cleared = self._worker_state(sandbox, job, clear=True) is not None
            watcher = ApprovalWatcher(
                self.approver,
                sandbox,
                job.picture_path,
                attempt.path / "approvals.jsonl",
                decide=self.decide,
                interval=self.approve_interval,
            )
            watcher.start()
            try:
                out = self._turn(attempt, job.session_key, job.message())
            finally:
                watcher.stop()
            turn = turn_record(out)
            attempt.save("turn-card.json", turn)
            if out.returncode:
                errors.append(_failure(ProfileError.from_cli("agent", out)))
        except Exception as exc:
            errors.append(_failure(exc))
            raise
        finally:
            state = self._worker_state(sandbox, job) if cleared else None
            received, declared = _picture_counts(state)
            counts = dict(picture_bytes_received=received, picture_bytes_declared=declared)
            attempt.save("job.json", asdict(job) | {"picture_path": job.picture_path} | counts)
            summary = dict(job_id=job.job_id, errors=errors, **counts)
            try:
                if binding is not None:
                    self.save_transcript(attempt, warm_turn, turn or self.warm_turn)
                    result = self._finish_card(
                        attempt, job, binding, turn, watcher, errors, render=prepared is None
                    )
                    result.requests_before = before
                    result.picture_bytes_received = received
                    result.picture_bytes_declared = declared
                    summary = asdict(result)
            except Exception as exc:
                errors.append(_failure(exc))
                if turn:
                    raise
            finally:
                attempt.save("summary.json", summary)
        return result

    def _finish_card(self, attempt, job, binding, turn, watcher, errors, *, render):
        version, sandbox, node = binding
        cards = self.intake.cards(job.job_id)
        attempt.save("intake-cards.json", cards)
        attempt.save("intake-requests.json", self.intake.requests(job.job_id))
        fetched = any(c.get("photo_sha256") for c in cards)
        logs, settle = self.settled_logs(sandbox, job.picture_path, wait=fetched)
        attempt.save("log-settle.json", settle)
        attempt.save("sandbox-logs.txt", logs)
        attempt.save("ocsf-events.json", self.gateway.supervisor_ocsf_events(sandbox))
        origin = self.counters(job.asset_id)
        attempt.save("origin-counters.json", origin)

        card = cards[-1] if cards else None
        matches = False
        if card is None:
            errors.append("the intake holds no card for this job")
        elif card.get("photo_sha256") is None:
            errors.append("the card was made without the picture")
        elif card["photo_sha256"] != job.asset_sha256:
            errors.append("the card holds a different picture than this job's")
        elif render and not errors:
            matches = self._ledger_digest(version, card, errors)

        approved = watcher.approved if watcher else None
        return CardResult(
            job_id=job.job_id,
            attempt=str(attempt.path),
            sandbox=sandbox,
            nodename=node,
            reply=turn.get("reply", ""),
            approved=approved is not None,
            policy_version=approved.policy_version if approved else None,
            cards=cards,
            card_sha256=card["card_sha256"] if card else None,
            ledger_version=version,
            ledger_digest_matches=matches,
            picture_allow_lines=settle["allow_lines"],
            origin=origin,
            errors=errors,
        )


def origin_requests(report: dict, helpers: Iterable[str] | None = None) -> int:
    """Total requests the origin counted, optionally for some helper ids only."""
    rows = report.get("helpers", {})
    keys = rows if helpers is None else [h for h in helpers if h in rows]
    return sum(int(rows[k].get("requests", 0)) for k in keys)
