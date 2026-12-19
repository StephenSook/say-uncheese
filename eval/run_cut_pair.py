"""OS04: OpenShell cuts a helper's open picture download when its grant is withdrawn.

Two arms run on the same stack, against the same paced origins on the worker VM:

- ``push``: the picture origin closes to new requests (open responses keep running), then
  the broker pushes the helper a policy without the picture grant. OpenShell must close
  the open download: a stale-generation closure after ``CONFIG:LOADED``, fewer bytes than
  the file at both ends, and the client (not the origin) closing first.
- ``withhold``: the origin closes to new requests the same way and nothing is pushed. The
  same open download must finish in full. The pair separates OpenShell's cut from our
  app's own action.

In both arms a download from the background origin (another host, also paced) runs in the
same sandbox and must finish, and the sandbox must still be running afterwards. Every arm
that completes writes ``os04.json`` into its attempt folder; an arm that raises writes none.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from contextlib import closing
from dataclasses import asdict, dataclass, field, replace
from hashlib import sha256
from pathlib import Path
from typing import Any

from services.broker.helpers import CardJob, HelperRunner
from services.broker.origin import OriginAdmin
from services.broker.takeback import LOADED_LINE
from services.evidence.collector import CONFIG, collect
from services.evidence.facts import cut as cut_fact
from services.evidence.facts import latest_load_ms
from services.ledger.ledger import Ledger

ARMS = ("push", "withhold")
FETCH = Path(__file__).with_name("os04") / "bg_fetch.py"
SANDBOX_FETCH = "/sandbox/os04/bg_fetch.py"


class CutError(RuntimeError):
    """The arm could not run as designed. The message says which step."""


@dataclass
class Asset:
    host: str  # public host, e.g. pictures.<vm>
    asset_id: str
    data_sha256: str
    size: int
    admin: OriginAdmin
    prefix: str  # "/p/" or "/b/"

    @property
    def url(self) -> str:
        return f"https://{self.host}{self.prefix}{self.asset_id}"


@dataclass
class ArmRecord:
    arm: str
    job_id: str
    helper_id: str
    attempt: str
    sandbox: str
    pace: dict
    picture_before: dict
    picture_after: dict
    background_after: dict
    background_fetch: dict
    pushed_version: int | None
    loaded_hash: str | None
    nodename_before: str
    nodename_after: str
    sandbox_phase_after: str
    card_reply: str
    cut: dict
    times: dict
    push_output: dict = field(default_factory=dict)
    background_before: dict = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    helper_bytes: int | None = None


ROW = ("requests", "bytes_sent", "completed", "closed_client", "closed_server", "closed_first")


EMPTY = dict.fromkeys(ROW[:-1], 0) | {"closed_first": "none"}


def _row(report: dict, helper_id: str, *, missing_ok: bool = False) -> dict:
    """One helper's counters. A missing row is an error unless this is a baseline."""
    row = report.get("helpers", {}).get(helper_id)
    if row is None:
        if missing_ok:
            return dict(EMPTY)
        raise CutError(f"the origin has no counters for {helper_id}")
    return {k: row[k] for k in ROW}


def open_downloads(row: dict) -> int:
    return row["requests"] - row["completed"] - row["closed_client"] - row["closed_server"]


def _wait(predicate, what: str, timeout: float, poll: float = 0.25):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        got = predicate()
        if got:
            return got
        time.sleep(poll)
    raise CutError(f"timed out waiting for {what}")


def _open(asset: Asset, helper_id: str, min_bytes: int) -> dict | None:
    # Polled before the helper's first request, so no row yet just means "not open".
    row = _row(asset.admin.counters(asset.asset_id), helper_id, missing_ok=True)
    return row if open_downloads(row) > 0 and row["bytes_sent"] >= min_bytes else None


SUBMITTED = re.compile(r"Policy version (\d+) submitted \(hash: ([0-9a-f]{8,64})\)")
INITIAL = "Acknowledged initial policy revision"


def parse_submitted(stdout: str | None, stderr: str | None) -> tuple[int, str] | None:
    """The one (version, hash prefix) OpenShell printed when it accepted our push."""
    found = {
        (int(m[1]), m[2]) for stream in (stdout, stderr) for m in SUBMITTED.finditer(stream or "")
    }
    return found.pop() if len(found) == 1 else None


def submitted_hash(push_output: dict) -> str | None:
    got = push_output.get("submitted")
    return got[1] if isinstance(got, (list, tuple)) and len(got) == 2 else None


def _loads(records: list[dict], helper_id: str | None = None) -> list[dict]:
    """Sandbox policy loads, scoped like the product facts when a helper is given."""
    return [
        r
        for r in records
        if r.get("layer") == CONFIG
        and r.get("event") == "LOADED"
        and r.get("origin") == "sandbox"
        and (helper_id is None or r.get("helper_id", helper_id) == helper_id)
    ]


def _sandbox_first(r: dict) -> int:
    return min(r["time_ms"], r.get("sandbox_time_ms", r["time_ms"]))


def prior_load(records: list[dict], helper_id: str) -> int:
    """The newest load before the push, on the sandbox clock, from a read that shows the start.

    A pre-push read without the starting load may be lagging, so it is refused.
    """
    starts = _loads(records, helper_id)
    if not any(str(r.get("sandbox_message", "")).startswith(INITIAL) for r in starts):
        raise CutError("the pre-push read does not show the sandbox's starting policy load")
    prior = latest_load_ms(records, helper_id)
    if prior is None:
        raise CutError("the pre-push read has no usable policy load")
    return prior


def read_prior_load(runner, gw, sandbox: str, job, helper_id: str) -> int:
    """Save a pre-push copy of the sandbox's logs beside the attempt and read its newest load."""
    roots = sorted(Path(runner.evidence_root).glob(f"*-{job.job_id}"))
    if not roots or not roots[-1].is_dir():
        raise CutError("the attempt folder is not ready for a pre-push read")
    snap = roots[-1] / "pre-push"
    snap.mkdir()
    # The broker writes the final job record only after the picture read ends.
    (snap / "job.json").write_text(json.dumps(asdict(job) | {"picture_path": job.picture_path}))
    (snap / "sandbox-logs.txt").write_text(gw.logs(sandbox))
    events = gw.supervisor_ocsf_events(sandbox)
    (snap / "ocsf-events.json").write_text(json.dumps(events, indent=2, default=str))
    return prior_load(collect(snap, gw.evidence), helper_id)


def _loaded_hash(
    records: list[dict], prior_ms: int, submitted: str | None, helper_id: str | None = None
) -> str | None:
    """The hash of the first load after `prior_ms` whose hash starts with the pushed one."""
    if not submitted:
        return None
    for r in sorted(_loads(records, helper_id), key=_sandbox_first):
        digest = r.get("policy_hash") or ""
        if _sandbox_first(r) > prior_ms and digest.startswith(submitted):
            return digest
    return None


def push_policy(gateway, sandbox: str, policy: Path) -> tuple[int | None, dict]:
    """Push the withdrawn policy and keep OpenShell's own words, confirmed or not.

    Returns the loaded version (None unless a whole stdout line says it loaded) and the
    command's exit code, stdout and stderr, so an unconfirmed push is evidence, not a crash.
    """
    out = gateway.run(
        "policy", "set", sandbox, "--policy", str(policy), "--yes", "--wait", timeout=120.0
    )  # fmt: skip
    submitted = parse_submitted(out.stdout, out.stderr)
    seen = {"returncode": out.returncode, "stdout": (out.stdout or "")[-4000:]}
    seen["stderr"] = (out.stderr or "")[-4000:]
    seen["submitted"] = list(submitted) if submitted else None
    # OpenShell 0.1.12 prints the confirmation on stderr; a whole line of one stream counts.
    for stream in (out.stdout, out.stderr):
        for line in (stream or "").splitlines():
            loaded = LOADED_LINE.fullmatch(line.strip())
            if loaded and int(loaded[2]) >= int(loaded[1]):
                if submitted and submitted[0] != int(loaded[1]):
                    return None, seen  # the confirmation is for another push
                return int(loaded[1]), seen
    return None, seen


def _phase(gateway, sandbox: str) -> str:
    out = gateway.run("sandbox", "get", sandbox)
    for line in (out.stdout or "").splitlines():
        if line.strip().lower().startswith("phase"):
            return line.split(":", 1)[1].strip()
    return "unknown"


def run_arm(
    runner: HelperRunner,
    *,
    arm: str,
    picture: Asset,
    background: Asset,
    withdrawn_policy: Path,
    ledger_path: Path,
    n: int = 0,
    open_timeout: float = 180.0,
) -> ArmRecord:
    if arm not in ARMS:
        raise ValueError(f"arm must be one of {ARMS}")
    gw = runner.gateway
    helper = f"helper-{arm}-{n}"
    job = CardJob(
        job_id=f"os04-{arm}-{os.getpid()}-{n}",
        helper_id=helper,
        session_key=f"agent:main:os04{arm[0]}{n}",  # short: OpenShell caps sandbox names
        asset_id=picture.asset_id,
        asset_sha256=picture.data_sha256,
        recipe_id="globe-v1",
    )
    times: dict[str, float] = {"start": time.time()}
    box: dict[str, Any] = {}

    def card():
        try:
            # SQLite connections belong to the thread that opened them: give this thread its own.
            with closing(Ledger(ledger_path)) as ledger:
                got = replace(runner, ledger=ledger).make_card(job)
            box["result"] = got
        except Exception as exc:  # noqa: BLE001 - kept in the record, never swallowed
            box["error"] = f"{type(exc).__name__}: {exc}"

    worker = threading.Thread(target=card, daemon=True)
    worker.start()
    # The picture download is open once the origin counts a request that has not ended.
    # If the card turn ends first (an error, or a card made without the picture), say so.
    try:
        opened = _wait(
            lambda: _open(picture, helper, 2 * 2048) or (not worker.is_alive() and "ended"),
            "the picture download to open",
            open_timeout,
        )
    except CutError as exc:
        roots = sorted(Path(runner.evidence_root).glob(f"*-{job.job_id}"))
        saved = sorted(p.name for p in roots[-1].iterdir()) if roots else []
        raise CutError(f"{exc}; attempt files so far: {saved}") from exc
    if opened == "ended":
        done = box.get("result")
        detail = box.get("error") or (done and f"reply {done.reply!r}, errors {done.errors}")
        raise CutError(f"the card turn ended before the picture download opened: {detail}")
    times["picture_open"] = time.time()
    sandbox = runner.sandbox_of(job.session_key)
    node_before = runner.nodename(sandbox)
    gw.upload(sandbox, FETCH.parent, "/sandbox")
    fetched: dict[str, Any] = {}
    bg_before = _row(background.admin.counters(background.asset_id), helper, missing_ok=True)

    def fetch():
        rc = None
        try:
            out = gw.exec(
                sandbox, "python3", "-B", SANDBOX_FETCH, background.url, helper, timeout=300
            )
            rc = out.returncode
            row = json.loads((out.stdout or "").strip().splitlines()[-1])
            if not isinstance(row, dict):
                raise ValueError("the result line is not an object")
            got = dict(row, rc=rc)
        except Exception as exc:  # noqa: BLE001 - kept in the record, never swallowed
            got = {"error": f"{type(exc).__name__}: {exc}", "rc": rc}
        fetched.update(got)

    control = threading.Thread(target=fetch, daemon=True)
    control.start()
    _wait(lambda: _open(background, helper, 2048), "the background download to open", 60)
    times["background_open"] = time.time()

    # Read OpenShell's loads before anything changes, so the withdrawal's load can be told
    # apart from the starting load on the sandbox's own clock.
    prior = read_prior_load(runner, gw, sandbox, job, helper)
    times["prior_load_ms"] = prior

    # Our app's own action, in both arms: close the origin to new requests.
    picture.admin.takeback(picture.asset_id)
    before = _row(picture.admin.counters(picture.asset_id), helper)
    times["origin_closed"] = time.time()
    version, pushed = None, {}
    if arm == "push":
        times["push_sent"] = time.time()
        version, pushed = push_policy(gw, sandbox, withdrawn_policy)
        times["push_returned"] = time.time()

    worker.join(timeout=300)
    control.join(timeout=300)
    if worker.is_alive() or control.is_alive():
        raise CutError("the card turn or the background download did not end")
    result = box.get("result")
    if result is None or box.get("error"):
        raise CutError(f"the card turn failed: {box.get('error')}")
    time.sleep(5)  # the gateway's copy of the sandbox log lags the sandbox by a moment
    attempt = Path(result.attempt)
    (attempt / "sandbox-logs.txt").write_text(gw.logs(sandbox))
    after = _row(picture.admin.counters(picture.asset_id), helper)
    bg_after = _row(background.admin.counters(background.asset_id), helper, missing_ok=True)
    node_after = runner.nodename(sandbox)
    phase = _phase(gw, sandbox)

    records = collect(attempt, gw.evidence)
    pushed_hash = submitted_hash(pushed) if arm == "push" else None
    loaded = _loaded_hash(records, prior, pushed_hash, helper) if arm == "push" else None
    fact = cut_fact(
        records,
        helper_id=helper,
        host=picture.host,
        size=picture.size,
        loaded_hash=loaded or "",
        prior_load_ms=prior,
        before=before,
        after=after,
    )
    pace = picture.admin.counters(picture.asset_id)
    record = ArmRecord(
        arm=arm,
        job_id=job.job_id,
        helper_id=helper,
        attempt=str(attempt),
        sandbox=sandbox,
        pace={k: pace.get(k) for k in ("chunk_size", "delay", "max_transfer_seconds")},
        picture_before=before,
        picture_after=after,
        helper_bytes=result.picture_bytes_received,
        background_after=bg_after,
        background_fetch=fetched,
        pushed_version=version,
        loaded_hash=loaded,
        nodename_before=node_before,
        nodename_after=node_after,
        sandbox_phase_after=phase,
        card_reply=result.reply,
        cut={"status": fact.status, "evidence": fact.evidence},
        times=times,
        push_output=pushed,
        background_before=bg_before,
    )
    record.problems = problems(record, picture.size, background.size)
    (attempt / "os04.json").write_text(json.dumps(asdict(record), indent=2, default=str))
    return record


def _number(value) -> bool:
    return type(value) in (int, float)


def problems(r: ArmRecord, picture_size: int, background_size: int) -> list[str]:
    """What this arm failed to show. Empty means the arm passed."""
    out: list[str] = []
    if r.nodename_before != r.nodename_after:
        out.append("the sandbox changed during the arm")
    if r.sandbox_phase_after.lower() != "ready":
        out.append(f"the sandbox is not running after the arm ({r.sandbox_phase_after})")

    bg = r.background_fetch
    if bg.get("rc") != 0 or "error" not in bg or bg["error"] is not None or bg.get("status") != 200:
        out.append(f"the background download failed ({bg.get('error') or bg.get('status')})")
    if not (bg.get("length") == bg.get("bytes") == background_size):
        out.append("the background download did not finish in full")
    b0, b1 = r.background_before or EMPTY, r.background_after
    counted = tuple(b1[k] - b0[k] for k in ("requests", "completed", "bytes_sent"))
    if counted != (1, 1, background_size):
        out.append("the background origin did not count one full download in this arm")
    if any(b1[k] != b0[k] for k in ("closed_client", "closed_server")):
        out.append("the background download was closed early")

    before, after = r.picture_before, r.picture_after
    if before["requests"] != 1 or open_downloads(before) != 1:
        out.append("the picture download was not the one open request when the origin closed")
    if after["requests"] != before["requests"]:
        out.append("the origin served a new picture request after it closed")
    if open_downloads(after):
        out.append("a picture download was still open after the arm")

    if type(r.helper_bytes) is not int:
        out.append("the helper did not record a picture byte count")
    elif r.arm == "push" and not 0 < r.helper_bytes < picture_size:
        out.append("the helper did not receive a partial picture")
    elif r.arm == "withhold" and r.helper_bytes != picture_size:
        out.append("the helper did not receive the full picture")

    if r.arm == "push":
        if r.pushed_version is None:
            said = (r.push_output.get("stdout") or r.push_output.get("stderr") or "").strip()
            out.append(f"OpenShell did not confirm the push: {said.splitlines()[-1:] or said!r}")
        if r.cut["status"] != "cut":
            out.append(f"no cut: {r.cut['evidence'].get('reason', r.cut['status'])}")
        if after["bytes_sent"] >= picture_size:
            out.append("the origin sent the whole picture")
        # On the sandbox's clock: the background connection was open across the load.
        load_ms = (r.cut["evidence"].get("load") or {}).get("time_ms")
        start, end = bg.get("started"), bg.get("ended")
        timed = _number(load_ms) and _number(start) and _number(end)
        if not (timed and start * 1000 < load_ms < end * 1000):
            out.append("the background download was not open across the withdrawal's load")
    else:
        if r.pushed_version is not None:
            out.append("the withheld arm pushed a policy")
        if r.card_reply != "CARD_READY":
            out.append(f"the withheld arm's card was not made ({r.card_reply})")
        if after["completed"] - before["completed"] != 1 or after["bytes_sent"] != picture_size:
            out.append("the withheld arm's download did not finish in full")
        if (
            any(after[k] != before[k] for k in ("closed_client", "closed_server"))
            or after["closed_first"] != "none"
        ):
            out.append("someone closed the withheld arm's download early")
    return out


CONTROL_RULE = """\
  # OS04 only (eval, never the product): the control download from the sandbox's Python
  # to the background host, so the pair shows a push cuts the picture and not this one.
  background_control:
    name: background_control
    endpoints:
      - host: {host}
        port: 443
        protocol: rest
        enforcement: enforce
        rules:
          - allow:
              method: GET
              path: /b/*
    binaries:
      - path: /usr/bin/python3.12
"""


def scrub(value, secrets: dict[str, str], root: str):
    """Replace secrets and the local root in every string, key or value, before JSON."""
    if isinstance(value, str):
        out = value.replace(root + "/", "").replace(root, ".")
        for secret, label in secrets.items():
            out = out.replace(secret, label)
        return out
    if isinstance(value, dict):
        return {scrub(k, secrets, root): scrub(v, secrets, root) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrub(v, secrets, root) for v in value]
    return value


def sanitized_json(obj, secrets: dict[str, str], root: Path) -> str:
    """JSON safe to commit: values are scrubbed before encoding, then the text is checked."""
    text = json.dumps(
        scrub(obj, secrets, str(root.resolve())), indent=2, default=str, ensure_ascii=False
    )
    return sanitized(text, secrets, root)


def sanitized(text: str, secrets: dict[str, str], root: Path) -> str:
    """Evidence text safe to commit: private asset ids become labels, local paths relative.

    Raises if a secret survives, so a sanitizer bug can never publish an id.
    """
    out = text.replace(str(root.resolve()) + "/", "")
    for secret, label in secrets.items():
        if len(secret) < 22:
            raise CutError("refusing to sanitize with a short secret")
        out = out.replace(secret, label)
    if any(secret in out for secret in secrets) or str(root.resolve()) in out:
        raise CutError("sanitizing left a private value in the evidence")
    return out


def eval_policy(base: Path, background_host: str, out: Path) -> Path:
    """The helper base policy plus the control rule, written to `out`.

    Both arms start from it, and the push arm pushes it again (it has no picture grant),
    so only the picture grant changes between before and after.
    """
    text = Path(base).read_text()
    if not text.rstrip().endswith("card-worker") or "network_policies:" not in text:
        raise CutError("the base policy no longer ends with the card_intake rule; update OS04")
    host = background_host.strip().lower()
    if not host or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789.-" for c in host):
        raise CutError("the background host must be a plain DNS name")
    Path(out).write_text(text.rstrip("\n") + "\n" + CONTROL_RULE.format(host=host))
    return Path(out)


def digest(path: Path) -> tuple[str, int]:
    data = Path(path).read_bytes()
    return sha256(data).hexdigest(), len(data)
