"""Record one public workshop and its OS04 control. Use deploy/run_core_scene.sh.

The wrapper frees the intake port between phases. Only the public subdirectory
leaves the worker. A failed attempt never becomes a passing run on retry.
"""

import argparse
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.request import Request
from wsgiref.simple_server import make_server

import yaml
from PIL import Image

import verify_evidence as base
from eval import core_scene
from eval import run_cut_pair as cp
from services.broker.gateway import Gateway
from services.broker.grants import Approver
from services.broker.helpers import CardJob, Decision, HelperRunner
from services.broker.origin import OriginAdmin, _build_opener
from services.broker.rebuild import prepare_card
from services.card_intake.server import IntakeApp, _QuietHandler, _ThreadedServer
from services.evidence.collector import WORKER, _ms, collect
from services.evidence.run_folder import _publish, write_run
from services.ledger import Denied, Ledger
from services.worker.__main__ import SharedPictures
from services.workshop.live_facts import SCENE_BACKGROUND_DONE
from tests.live.scripted import ScriptedProfile
from tests.renderer.fixtures import snowman

APP = Path("/opt/say-uncheese/app")
ROOT = Path(__file__).resolve().parents[1]
_OPENER = _build_opener()
MIN_BYTES = 2 * 2048
# The worker may wait 120 s for a cut helper to end its turn, then reads three settled logs,
# for each of three helpers in turn: 405 s, plus the policy pushes. The web page has no limit.
TAKEBACK_SECONDS = 480
# At the installed pace this transfer takes 14.5 s. A sandbox asks for its policy every 10 s,
# so the transfer spans the load. It ends before the first cut is saved.
BACKGROUND = bytes(30 * 2048)
PRIVATE = re.compile(
    r"(?i)bearer\s|cookie|authorization|(?:token|password|secret|api[_-]?key)\b|"
    r"-----BEGIN |/(?:home|Users|root|tmp|etc/say-uncheese|opt/say-uncheese/state)/"
)


class Refused(ValueError):
    """A check in this file failed. Its message is fixed text; detail holds only integers."""

    def __init__(self, reason, detail=None):
        super().__init__(reason)
        self.detail = detail or {}
        assert all(type(value) is int for value in self.detail.values())


def require(ok, reason, **detail):
    if not ok:
        raise Refused(reason, detail)


def installed_release():
    build = (APP / "RELEASE").read_text().strip()
    require(re.fullmatch("[0-9a-f]{40}", build), "release marker")
    require(APP.resolve() == Path.cwd() == ROOT == APP.parent / "releases" / build, "release tree")
    return build


def services_active():
    return all(
        subprocess.run(
            ["systemctl", "is-active", "--quiet", f"say-uncheese-{name}.service"], timeout=10
        ).returncode
        == 0
        for name in ("worker", "api", "picture", "background")
    )


def drawing():
    # Keep every pixel. The compressed fixture fits in very few origin chunks.
    out = BytesIO()
    with Image.open(BytesIO(snowman())) as image:
        image.save(out, "PNG", compress_level=0)
    return out.getvalue()


def assets(work):
    def admin(kind, port):
        path = Path(os.environ["CREDENTIALS_DIRECTORY"]) / (kind + ".env")
        prefix = kind.upper() + "_ADMIN_TOKEN="
        (token,) = [s[len(prefix) :] for s in path.read_text().splitlines() if s.startswith(prefix)]
        return OriginAdmin(f"http://127.0.0.1:{port}", token)

    host = os.environ["SAY_UNCHEESE_PICTURE_HOST"]
    bg_host = os.environ["SAY_UNCHEESE_BACKGROUND_HOST"]
    require(host.startswith("pictures.") and bg_host == "backgrounds." + host[9:], "origin hosts")
    png = drawing()
    bg_id = (work / "background").read_text().strip()
    return (
        cp.Asset(
            host,
            "c" + secrets.token_hex(16),
            sha256(png).hexdigest(),
            len(png),
            admin("picture", 8090),
            "/p/",
        ),
        cp.Asset(
            bg_host,
            bg_id,
            sha256(BACKGROUND).hexdigest(),
            len(BACKGROUND),
            admin("background", 8092),
            "/b/",
        ),
    )


class Visitor:
    def __init__(self, host):
        self.url = "https://api." + host.removeprefix("pictures.") + "/v1/workshops"
        self.token = None
        reply = self.call("")
        self.wid, self.token = reply["workshop_id"], reply["token"]
        require(re.fullmatch(r"[\w-]{22,64}", self.wid, re.ASCII) and self.token, "session")
        self.url += "/" + self.wid

    def call(self, route, fields=None, *, png=None):
        get = route.startswith(("/receipt", "/events"))
        data = None if get else png or json.dumps(fields or {}).encode()
        headers = {"Content-Type": "image/png" if png else "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        req = Request(self.url + route, data=data, headers=headers, method="GET" if get else "POST")
        wait = TAKEBACK_SECONDS if route == "/takeback" else 120
        with _OPENER.open(req, timeout=wait) as response:
            if route.startswith("/events"):
                return [base.loads(line) for line in response]
            return base.loads(response.read())

    def grant(self, picture):
        require(self.call("/grant")["granted"] is True, "grant")
        seq = 0
        helpers = []
        approved = set()
        jobs = {}

        def poll():
            nonlocal seq, helpers
            for row in self.call(f"/events?after={seq}&wait=1"):
                require(row["seq"] == seq + 1, "event gap")
                seq += 1
                name, data = row["name"], row["data"]
                if name == "workshop.ready":
                    helpers = data["helpers"]
                elif name == "card.queued" and data["picture"]:
                    jobs.setdefault(data["helper"], data)
                elif name == "access.requested":
                    helper = data["helper"]
                    require(
                        helper in helpers
                        and helper not in approved
                        and data["method"] == "GET"
                        and data["host"] == picture.host
                        and data["path"] == "/p/" + picture.asset_id
                        and data["binary"] == WORKER,
                        "unexpected request",
                    )
                    reply = self.call("/approve", {"request": data["request"]})
                    require(reply["approved"] is True, "approval")
                    approved.add(helper)
            # A failed boot has no event of its own. Without this the run waited
            # ten minutes for helpers that never started.
            require(self.call("/receipt")["state"] != "failed", "the workshop failed")
            return helpers and approved == set(helpers)

        require(cp._wait(poll, "all helper approvals", 600), "approvals")
        helper = helpers[0]
        card = jobs[helper]
        require(re.fullmatch("c[1-9][0-9]*", card["card"]), "card id")
        return CardJob(
            "card-" + card["card"][1:],
            helper,
            "agent:main:" + helper,
            picture.asset_id,
            picture.data_sha256,
            card["template"],
        )


def product_gateway(room, previous, sandbox):
    # A live worker owns one gateway. Never reuse a directory from before the grant.
    states = [
        p
        for p in Path("/tmp").glob("su.*")
        if p not in previous
        and not p.is_symlink()
        and p.stat().st_uid == os.getuid()
        and (p / "gateway.toml").is_file()
    ]
    gw = Gateway(evidence=room / "gateway")
    (gw.state,) = states
    # The worker made this sandbox. Evidence reads refuse one that is not on the list.
    gw.sandboxes.append(sandbox)
    return gw


@dataclass
class Probe:
    gateway: Gateway
    evidence_root: Path
    nodename = HelperRunner.nodename


def mark_background_done(room):
    """Tell the worker the background fetch returned, so it may save the cut (one per room)."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    os.close(os.open(room / SCENE_BACKGROUND_DONE, flags, 0o600))


def watch_background(future, room):
    # The fetch printed its end time before gw.exec returned, so the marker comes later.
    # It records only that the fetch returned; the verifier checks how it ended. A fetch
    # that raised returned no end time, so it writes no marker.
    def done(finished):
        if not finished.cancelled() and finished.exception() is None:
            mark_background_done(room)

    future.add_done_callback(done)


def background_fetch(gw, sandbox, background, helper):
    result = gw.exec(
        sandbox, "python3", "-B", cp.SANDBOX_FETCH, background.url, helper, timeout=300
    )
    row = json.loads(result.stdout.strip().splitlines()[-1])
    require(row["url"] == background.url, "background URL")
    return dict(row, rc=result.returncode)


def broker_rows(room, wid, digest, revision):
    rows = []
    for i, line in enumerate((room / "takeback/events.jsonl").read_bytes().splitlines(), 1):
        row = base.loads(line)
        require(
            (row["workshop"], row["asset"], row["revision"]) == (wid, digest, revision),
            "mixed withdrawal",
        )
        if "version" in row:
            row["policy_version"] = row.pop("version")
        rows.append(dict(row, layer="broker", source=f"events.jsonl:{i}", time_ms=_ms(row["time"])))
    return rows


def ledger_rows(room, digest):
    # Keep the events of this picture's cards, of their replacements and of the items that
    # the ledger compares. Use the ledger's scope, independent of the receipt, so a missing
    # retirement or send still fails.
    uri = (room / "ledger.db").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        rows = db.execute(
            """
            SELECT seq,kind,version,revision FROM events
            WHERE asset=? OR version IN (SELECT version FROM dependencies WHERE asset=?)
               OR version IN (SELECT id FROM versions WHERE replaces IS NOT NULL)
               OR version IN (SELECT version_id FROM withdrawal_snapshots)
            ORDER BY seq""",
            (digest, digest),
        )
        return [
            dict(
                layer="ledger",
                source=f"ledger.db:events:{seq}",
                event=kind,
                version=v,
                revision=rev,
                time_ms=None,
            )
            for seq, kind, v, rev in rows
        ]


def with_saved(found, saved):
    """Put the product's own copy of one event in place of the same event read later.

    LiveFacts filters non-OCSF lines, so the same supervisor event can have another mirror
    line number. Any other row stays, including a conflict.
    """
    for index, row in enumerate(found):
        if row == saved or (
            saved.get("uid") and row == saved | {"sandbox_source": row.get("sandbox_source")}
        ):
            return [*found[:index], saved, *found[index + 1 :]]
    return [*found, saved]


def picture_rows(records, helper, host):
    """Every network line of this helper that names the picture host."""
    return [
        row
        for row in records
        if row["layer"] in ("openshell_network", "openshell_http")
        and row.get("origin") == "sandbox"
        and row.get("helper_id", helper) == helper
        and host.lower() in (row.get("host"), row.get("sandbox_host"))
    ]


# A helper writes its own commands, so only these fields of a call may be published.
CALL_FIELDS = (
    "layer event source time_ms end_ms joined partners tool tool_call_id command workdir"
    " exit_code result result_source"
).split()


def helper_call(records, job, host):
    """The helper's own tool call that opened the picture download, as OpenClaw saved it."""
    request = core_scene.one(
        records,
        "picture request",
        layer="openshell_http",
        event="allow",
        method="GET",
        host=host.lower(),
        path=job["picture_path"],
    )
    require(request["joined"] is True, "no helper call for the download")
    call = core_scene.one(
        records,
        "helper call",
        layer="agent",
        event="call",
        source=request["call_source"],
        tool_call_id=request["tool_call_id"],
    )
    call = {key: call[key] for key in CALL_FIELDS if key in call}
    if call.get("workdir") != core_scene.FOLDER:
        # It changes nothing for a command that names the script's folder itself.
        call.pop("workdir", None)
    require(core_scene.ran_card_script(call, job), "unexpected helper command")
    # Never save any other words. They could be the helper's own.
    require(core_scene.was_cut(call), "unexpected helper answer")
    return call


def measurement(attempt, picture, helper, job_id):
    saved = base.loads((attempt / "job.json").read_bytes())
    received = saved.get("picture_bytes_received")
    require(
        type(received) is int and saved.get("picture_bytes_declared") == picture.size,
        "worker count",
    )
    records = collect(attempt)
    job = core_scene.one(records, "job", layer="app", event="job", job_id=job_id)
    require(
        job["asset_id"] == picture.asset_id
        and job["asset_sha256"] == picture.data_sha256
        and job["helper_id"] == helper,
        "wrong job",
    )
    return received, job, records


def product(work, picture, background, private):
    times = {"start": time.time()}
    api = Visitor(picture.host)
    asset = api.call("/picture", png=drawing())["asset_id"]
    private.update({asset: "<picture-push>", api.token: "<session>", api.wid: "<workshop>"})
    picture = replace(picture, asset_id=asset)
    root = Path(os.environ["SAY_UNCHEESE_EVIDENCE_ROOT"])
    (room,) = [
        p.parent
        for p in root.glob("tmp*/teardown.json")
        if base.loads(p.read_bytes()).get("workshop") == api.wid
    ]
    require(base.loads((room / "teardown.json").read_bytes())["origin"] == asset, "origin binding")
    # Request the OS04 rule only for this workshop, before boot. The worker
    # must validate it against its own host and base. Never edit a live policy.
    policy = room / "core-scene.yaml"
    policy.touch(exist_ok=False)
    cp.eval_policy(ROOT / "policy/helper.base.yaml", background.host, policy)
    previous = set(Path("/tmp").glob("su.*"))
    job = api.grant(picture)
    helper = job.helper_id
    (attempt,) = (room / "attempts").glob("*-" + job.job_id)
    start = core_scene.one(
        [base.loads(line) for line in (attempt / "approvals.jsonl").read_bytes().splitlines()],
        "approval",
        event="start",
        picture_path=job.picture_path,
    )
    sandbox = start["sandbox"]
    gw = product_gateway(room, previous, sandbox)
    runner = Probe(gw, attempt.parent)
    node = runner.nodename(sandbox)
    phase = cp._phase(gw, sandbox)
    require(phase.lower() == "ready", "initial phase")
    gw.upload(sandbox, cp.FETCH.parent, "/sandbox")
    require(cp._wait(lambda: cp._open(picture, helper, MIN_BYTES), "picture", 180), "picture")
    times["picture_open"] = time.time()
    baseline = cp._row(background.admin.counters(background.asset_id), helper, missing_ok=True)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(background_fetch, gw, sandbox, background, helper)
        watch_background(future, room)
        require(
            cp._wait(lambda: cp._open(background, helper, 2048), "background", 60), "background"
        )
        times["background_open"] = time.time()
        times["prior_load_ms"] = cp.read_prior_load(runner, gw, sandbox, job, helper)
        report = picture.admin.counters(asset)
        opened = cp._row(report, helper)
        require(
            opened["requests"] == cp.open_downloads(opened) == 1
            and MIN_BYTES <= opened["bytes_sent"] < picture.size,
            "picture window",
            requests=int(opened["requests"]),
            open=int(cp.open_downloads(opened)),
            bytes_sent=int(opened["bytes_sent"]),
            size=int(picture.size),
            min_bytes=int(MIN_BYTES),
            after_open_ms=round((time.time() - times["picture_open"]) * 1000),
        )
        times["push_sent"] = time.time()
        reply = api.call("/takeback")
        times["push_returned"] = time.time()
        require(reply["status"] == "complete", "takeback")
        fetched = future.result(timeout=300)

    def done():
        receipt = api.call("/receipt")
        return receipt if receipt["state"] == "done" else None

    receipt = cp._wait(done, "receipt", 120)
    require(receipt["takeback"] == "complete", "receipt")
    rows = broker_rows(room, api.wid, picture.data_sha256, reply["revision"])
    one = core_scene.one
    require(
        one(rows, "commit", event="takeback.committed")["bindings"][helper] == sandbox, "binding"
    )
    times["origin_closed"] = (
        one(rows, "origin", event="origin.closed_to_new_requests")["time_ms"] / 1000
    )
    policy = one(rows, "policy", event="policy.loaded", helper=helper)
    require(policy.get("submitted"), "no sent policy")
    cut = one(rows, "cut", event="download.cut", helper=helper)["evidence"]
    require(
        cut["size"] == picture.size
        and cut["host"] == picture.host
        and cut["before"]["bytes_sent"] >= opened["bytes_sent"]
        and cut["after"] == cp._row(picture.admin.counters(asset), helper),
        "cut counters",
    )
    received, app_job, records = measurement(attempt, picture, helper, job.job_id)
    summary = one(records, "ledger", layer="app", event="ledger", job_id=job.job_id)
    require(
        job.job_id == f"card-{summary['ledger_version']}" and summary["sandbox"] == sandbox,
        "job binding",
    )
    answer = base.loads((attempt / "summary.json").read_bytes()).get("reply", "")
    require(re.fullmatch("[A-Z_]{0,40}", answer), "unexpected helper reply")
    arm = cp.ArmRecord(
        arm="push",
        job_id=job.job_id,
        helper_id=helper,
        attempt=attempt.name,
        sandbox=sandbox,
        pace={k: report[k] for k in cp.PACE},
        picture_before=cut["before"],
        picture_after=cut["after"],
        background_before=baseline,
        background_after=cp._row(background.admin.counters(background.asset_id), helper),
        background_fetch=fetched,
        pushed_version=policy["policy_version"],
        loaded_hash=cut["load"]["policy_hash"],
        nodename_before=node,
        nodename_after=runner.nodename(sandbox),
        sandbox_phase_after=cp._phase(gw, sandbox),
        card_reply=answer,
        cut=dict(status="cut", evidence=cut),
        times=times,
        push_output=reply | {"submitted": policy["submitted"]},
        helper_bytes=received,
    )
    loads = with_saved(cp._loads(records, helper), cut["load"])
    # The offline check looks for a second closure here, so it needs every line of this host.
    network = with_saved(picture_rows(records, helper, picture.host), cut["deny"])
    call = helper_call(records, app_job, picture.host) | {"helper_id": helper}
    evidence = [app_job, summary, call, *loads, *network]
    evidence += [*ledger_rows(room, picture.data_sha256), *rows]
    return arm, dict(
        records=evidence, receipt=receipt, sandbox_phase_before=phase, picture_at_request=opened
    )


@contextmanager
def control_stack(work, picture, background):
    policy = cp.eval_policy(
        ROOT / "policy/helper.base.yaml", background.host, work / "control.yaml"
    )
    boundary = yaml.safe_load((ROOT / "policy/boundary/no-photo.yaml").read_bytes())
    boundary["network_policies"]["backgrounds"]["endpoints"][0]["host"] = background.host
    limit = work / "boundary.yaml"
    limit.write_text(yaml.safe_dump(boundary))
    gw = Gateway(name="su-os04", evidence=work / "gateway")
    profile = ScriptedProfile(
        gw,
        os.getenv("SAY_UNCHEESE_SANDBOX_IMAGE", "say-uncheese-sandbox:live"),
        policy,
        ROOT / "openclaw/skills",
    )
    ledger_path = work / "control.db"
    intake = IntakeApp(work / "intake", socket_timeout=30)
    with (
        closing(Ledger(ledger_path)) as ledger,
        make_server("127.0.0.1", 8091, intake, _ThreadedServer, _QuietHandler) as server,
    ):
        ledger.grant(picture.data_sha256)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            gw.start()
            try:
                approver = Approver(
                    gw.channel,
                    sandbox_workspace="default",
                    picture_host=picture.host,
                    picture_port=443,
                    worker_binary=WORKER,
                    prover=gw.prefix / "bin/openshell-prover",
                    boundary_base=limit,
                )
                runner = HelperRunner(
                    profile,
                    gw,
                    intake,
                    ledger,
                    approver,
                    picture.admin.counters,
                    picture.host,
                    work / "attempts",
                    lambda _: Decision(True, "test-fixture:os04"),
                )
                SharedPictures(os.environ["SAY_UNCHEESE_ORIGIN_ROOT"]).put(
                    picture.asset_id, drawing()
                )
                try:
                    yield runner, policy, ledger_path
                finally:
                    picture.admin.purge(picture.asset_id)
            finally:
                for names in profile.sandboxes().values():
                    gw.sandboxes.extend(n for n in names if n not in gw.sandboxes)
                report = gw.stop()
                require(not report["errors"] and not gw.leftover_containers(), "control cleanup")
        finally:
            server.shutdown()
            thread.join(timeout=10)
            require(not thread.is_alive(), "intake cleanup")


def withheld(work, picture, background, private):
    private[picture.asset_id] = "<picture-withhold>"
    with control_stack(work, picture, background) as (runner, policy, ledger):
        arm = cp.run_arm(
            runner,
            arm="withhold",
            picture=picture,
            background=background,
            withdrawn_policy=policy,
            ledger_path=ledger,
        )
        received, job, _ = measurement(Path(arm.attempt), picture, arm.helper_id, arm.job_id)
        require(arm.arm == "withhold" and received == arm.helper_bytes, "control count")
        return arm, dict(records=[job])


def controls(work, digest):
    """Try a stale delivery fence and an invalid replacement in a separate ledger."""
    with closing(Ledger(work / "checks.db")) as ledger:
        prepare_card(ledger, "test", digest, "globe-v1")
        revision = ledger.grant(digest)
        original = ledger.queue("test", [digest], revision)
        ledger.render(original, lambda _: drawing())
        ledger.collect(original)
        stale = ledger.authorize(original, revision)
        change = ledger.take_back(digest)
        (replacement,) = change.replacements
        ledger.render(replacement, lambda _: drawing())
        ledger.collect(replacement)
        current = ledger.authorize(replacement, change.revision)
        results = []
        for name, fence, reason in (
            ("old-permission", stale, "Stale revision"),
            ("delivery-verifier", current, "withdrawn"),
        ):
            observed = False
            try:
                ledger.send(fence.version_id, fence)
            except Denied as exc:
                observed = str(exc) == reason
            results.append(
                dict(
                    name=name,
                    expected=True,
                    observed=observed,
                    passed=observed,
                    evidence=dict(version=fence.version_id, expected_denial=reason),
                )
            )
        return results


def record_arm(work, phase, build):
    picture, background = assets(work)
    private = {
        picture.admin.token: "<admin>",
        background.admin.token: "<admin>",
        background.asset_id: "<background>",
    }
    measure = product if phase == "push" else withheld
    arm, details = measure(work, picture, background, private)
    arm.problems = list(
        dict.fromkeys(arm.problems + cp.problems(arm, picture.size, background.size))
    )
    result = dict(details, arm=asdict(arm), build=build)
    safe = cp.sanitized_json(result, private, work)
    require(
        not PRIVATE.search(safe) and all(value not in safe for value in private), "private data"
    )
    with (work / (phase + ".json")).open("x") as file:
        file.write(safe)
    require(not arm.problems, phase + " failed")


def finish(work, folder, attempt, build):
    push, other = [base.loads((work / (name + ".json")).read_bytes()) for name in cp.ARMS]
    require(push["build"] == other["build"] == build, "build changed")
    pair = {"push": push["arm"], "withhold": other["arm"]}
    passed = all(not arm["problems"] for arm in pair.values())
    control = dict(
        name="cut-pair",
        expected=True,
        observed=passed,
        passed=passed,
        build=build,
        evidence=pair,
        helper_bytes={name: a["helper_bytes"] for name, a in pair.items()},
        helper_bytes_source="helper_reported",
        background_started_by="harness",
        sandbox_phase_before=push["sandbox_phase_before"],
        picture_at_request=push["picture_at_request"],
    )
    checks = controls(work, push["records"][0]["asset_sha256"])
    with TemporaryDirectory(dir=work) as tmp:
        stage = Path(tmp) / folder.name
        write_run(
            stage,
            build=build,
            scenario=attempt["scenario"],
            started_at=attempt["started_at"],
            finished_at=datetime.now(UTC).isoformat(),
            complete=True,
            records=push["records"] + other["records"],
            receipt=push["receipt"],
            controls=[*checks, control],
            attempts=[attempt | dict(outcome="pass")],
            inputs={k: sha256((ROOT / k).read_bytes()).hexdigest() for k in base.INPUTS},
        )
        results = core_scene.verify(stage)
        require(not any(results.values()), "verify " + " ".join(k for k, v in results.items() if v))
        _publish(stage, folder)


# The waits in this file. Only these names may appear in a record.
WAITS = ("all helper approvals", "picture", "background", "receipt")


def ran_out(error):
    """The name of the wait that ran out, when it is one of ours."""
    if isinstance(error, cp.CutError):
        for name in WAITS:
            if str(error) == f"timed out waiting for {name}":
                return name
    return None


def step(work, stamp, phase):
    """Run once per phase. Keep sanitized partial arms on any failure."""
    folder = work / "public" / stamp
    folder.parent.mkdir(exist_ok=True)
    if folder.exists() or folder.is_symlink():
        return 1
    start = work / "attempt.json"
    attempt = dict(run_id=stamp, scenario="core-scene", started_at=datetime.now(UTC).isoformat())
    try:
        if phase != "push" and start.exists():
            attempt = base.loads(start.read_bytes())
            require(attempt["run_id"] == stamp, "attempt changed")
        build = installed_release()
        if phase == "push":
            attempt["build"] = build
            with start.open("x") as file:
                json.dump(attempt, file)
            require(services_active(), "services")
        elif phase == "withhold":
            (work / "withhold.started").touch(exist_ok=False)
            require(
                base.loads((work / "push.json").read_bytes())["build"] == build, "control release"
            )
        elif phase == "finish":
            require(services_active(), "service restoration")
            finish(work, folder, attempt, build)
            return 0
        else:
            raise ValueError("aborted")
        record_arm(work, phase, build)
        require(installed_release() == build, "release changed")
        return 0
    except Exception as error:
        timeout = isinstance(error, (TimeoutError, subprocess.TimeoutExpired)) or (
            isinstance(error, cp.CutError) and str(error).startswith("timed out")
        )
        attempt.update(
            outcome="timeout" if timeout else "fail", phase=phase, error=type(error).__name__
        )
        if waited := ran_out(error):
            attempt["waiting_for"] = waited
        if isinstance(error, Refused) and error.detail:
            attempt["detail"] = error.detail
        folder.mkdir()
        (folder / "attempts.jsonl").write_text(json.dumps(attempt) + "\n")
        for name in cp.ARMS:
            path = work / (name + ".json")
            if path.is_file():
                (folder / path.name).write_bytes(path.read_bytes())
        # Print only the reasons this file writes itself. Other text can name a sandbox.
        shown = f": {error}" if isinstance(error, Refused) else ""
        if waited:
            shown = f": no {waited} in time"
        print(f"Core scene failed {phase} {type(error).__name__}{shown}", file=sys.stderr)
        return 1


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("phase", choices=(*cp.ARMS, "finish", "abort"))
    parser.add_argument("work", type=Path)
    parser.add_argument("stamp")
    args = parser.parse_args()
    require(re.fullmatch(r"[0-9]{8}T[0-9]{6}\.[0-9]{6}Z", args.stamp), "stamp")
    return step(args.work, args.stamp, args.phase)


if __name__ == "__main__":
    raise SystemExit(main())
