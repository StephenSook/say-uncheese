"""Exercise the real runner, intake, broker and ledger without starting a listener."""

import errno
import fcntl
import json
import os
import secrets
import socket
import stat
import subprocess
import sys
import time
from contextlib import closing, nullcontext
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import grpc
import pytest
from PIL import Image

from services.broker import openclaw_profile, settle
from services.broker.gateway import Gateway, GatewayError
from services.broker.grants import Approved, Approver, Shown
from services.broker.helpers import Decision, RunError
from services.broker.openclaw_profile import (
    HelperProfile,
    ProfileError,
    _unpack_capped,
    ollama_route,
)
from services.broker.origin import OriginAdmin
from services.broker.takeback import check_order
from services.evidence.collector import WORKER
from services.guard.gen import openshell_pb2_grpc as rpc
from services.guard.gen import sandbox_pb2 as sb
from services.ledger import Ledger
from services.model_proxy import ModelProxy
from services.picture.server import PictureApp
from services.renderer_py.render import approved_recipe, render
from services.workshop import live as live_module
from services.workshop.environment import CardRequest, PartialBoot
from services.workshop.live import LiveEnvironment, LiveSettings
from services.workshop.live_facts import LiveFacts
from services.workshop.service import Workshops
from tests.api.test_images import PNG
from tests.card_intake.test_server import request
from tests.evidence.test_facts import (
    ALLOW,
    DECISION,
    DENY,
    FIXTURES,
    HOST,
    JOB,
    LOAD,
    LOAD_MS,
    at,
    record,
)
from tests.workshop.test_live_facts import INITIAL, LOADED, SUBMIT

ASSET = JOB["asset_id"]
DIGEST = sha256(PNG).hexdigest()
HELPER = "helper-1"
NODE = "abcdef012345"

CLI = """
import json,os,sys
from pathlib import Path
root=Path(__file__).parent
assert 'PRIVATE_ADMIN' not in os.environ and 'SAY_UNCHEESE_SESSION_KEY' not in os.environ
args=sys.argv[3:]
with (root/'calls').open('a') as f:
    print(json.dumps(args),file=f)
if (root/'fail').exists() and (root/'fail').read_text() in ' '.join(args):
    sys.exit(1)
if args[:2]==['sandbox','delete']:
    (root/('deleted-'+args[2])).touch()
elif args[0]=='logs':
    print((root/'logs').read_text())
elif args[:2]==['policy','set']:
    print((root/'push').read_text(),file=sys.stderr)
    with (root/'logs').open('a') as f:
        print((root/'load').read_text(),file=f)
elif args[:2]==['sandbox','exec']:
    if args[-1] in ("warm","-n","card") or "card" in args:
        print('abcdef012345')
    else:
        with (root/'logs').open('a') as f:
            print((root/'denied').read_text(),file=f)
        print('NO_ACCESS')
        sys.exit(1)
"""


@pytest.fixture
def stack(tmp_path, monkeypatch):
    cli = tmp_path / "openshell"
    cli.write_text(f"#!{sys.executable} -B\n" + CLI)
    cli.chmod(0o700)
    for name, value in {
        "logs": INITIAL + "\n" + at(ALLOW, LOAD_MS - 10) + "\n",
        "push": SUBMIT + LOADED,
        "load": LOAD,
        "denied": DENY,
    }.items():
        (tmp_path / name).write_text(value)
    private = secrets.token_urlsafe()
    monkeypatch.setenv("PRIVATE_ADMIN", private)
    monkeypatch.setenv("SAY_UNCHEESE_SESSION_KEY", secrets.token_urlsafe())
    for name, value in {
        "PICTURE_HOST": HOST,
        "PICTURE_ADMIN": "http://127.0.0.1:8090",
        "PICTURE_TOKEN_ENV": "PRIVATE_ADMIN",
        "BACKGROUND_HOST": "background.example.test",
        "ORIGIN_ROOT": str(tmp_path / "origin"),
        "EVIDENCE_ROOT": str(tmp_path / "evidence"),
        "GATEWAY_CLI": str(cli),
        "HELPER_COUNT": "1",
        "GATEWAY_ENDPOINT": "https://127.0.0.1:17691",
    }.items():
        monkeypatch.setenv("SAY_UNCHEESE_" + name, value)
    settings = LiveSettings.from_env()
    path = tmp_path / "room" / "ledger.db"
    path.parent.mkdir()
    with closing(Ledger(path)) as ledger:
        for template in ("globe-v1", "foil-v1"):
            ledger.pin_recipe(template, DIGEST, json.dumps(approved_recipe(template)))
        ledger.grant(DIGEST)
    app = PictureApp(settings.config.origin_root)
    app.put(ASSET, PNG)
    server = Mock()
    stopped = Event()
    server.serve_forever.side_effect = lambda: stopped.wait(10)
    server.shutdown.side_effect = stopped.set
    case = SimpleNamespace(
        settings=settings,
        path=path,
        app=app,
        server=server,
        boxes={},
        phase=live_module.api.SANDBOX_PHASE_READY,
        profile_methods={
            name: getattr(HelperProfile, name) for name in ("build", "agent_turn", "sandboxes")
        },
        reads=0,
        origin_run="a" * 32,
        approved=Event(),
        calls=lambda: [json.loads(line) for line in (tmp_path / "calls").read_text().splitlines()],
    )

    def start(gw):
        assert gw.guard_ledger == path
        gw.state = tmp_path / "state"
        gw.state.mkdir()
        (gw.state / "home").mkdir()
        gw._ready = True
        gw.proc = Mock(pid=123, returncode=None)
        gw.proc.poll.return_value = None
        gw._guard = Mock(pid=124, returncode=None)
        decisions = path.with_name("decisions.jsonl")
        decisions.touch()
        gw._decisions = (decisions, 0)
        return gw

    def terminate(proc):
        if proc:
            proc.returncode = 0

    def turn(profile, session, message, timeout):
        helper = session.split(":")[-1]
        case.boxes[session] = ["box-" + helper]
        if "uname" in message:
            return profile.gateway.exec("box-" + helper, "warm")
        job = message.split("Job id: ")[1].split(".")[0]
        item = case.env.intake.jobs[job]
        assert case.approved.wait(3)
        request(
            case.env.intake,
            "POST",
            f"/intake/{job}",
            201,
            PNG,
            HTTP_X_SANDBOX_ID=NODE,
            HTTP_X_HELPER_ID=helper,
            HTTP_X_RECIPE_ID=next(iter(item.recipes)),
            HTTP_X_PHOTO="present",
            CONTENT_LENGTH=str(len(PNG)),
            CONTENT_TYPE="application/octet-stream",
        )
        case.reads += 1
        return profile.gateway.exec("box-" + helper, "card", job)

    def counters(admin, asset):
        row = dict(
            requests=case.reads,
            completed=case.reads,
            bytes_sent=len(PNG) * case.reads,
            closed_client=0,
            closed_server=0,
            closed_first="none",
        )
        helpers = {HELPER: row}
        closed = {"helpers": helpers, "folded_ids": 0}
        return {"run": case.origin_run, "helpers": helpers, "at_takeback": closed}

    monkeypatch.setattr(OriginAdmin, "counters", counters)

    def action(name):
        def post(admin, asset, **kwargs):
            from tests.picture.wsgi import request as origin

            origin(app, f"/admin/{asset}/{name}", method="POST", auth=private)

        return post

    monkeypatch.setenv("PICTURE_ADMIN_TOKEN", private)
    monkeypatch.setattr(OriginAdmin, "takeback", action("takeback"))
    monkeypatch.setattr(OriginAdmin, "purge", action("purge"))
    proxy = Mock()
    proxy_stopped = Event()
    proxy.serve_forever.side_effect = lambda: proxy_stopped.wait(10)
    proxy.shutdown.side_effect = proxy_stopped.set
    case.proxy_server = proxy
    case.listen = Mock(
        side_effect=lambda host, port, app, *_: proxy if isinstance(app, ModelProxy) else server
    )
    monkeypatch.setattr("services.workshop.live.make_server", case.listen)
    case.sweep = Mock(return_value=[])
    monkeypatch.setattr("services.workshop.live.remove_sandbox_containers", case.sweep)
    monkeypatch.setattr(Gateway, "start", start)
    monkeypatch.setattr(Gateway, "_terminate", staticmethod(terminate))
    monkeypatch.setattr(Gateway, "guard_alive", lambda self: True)
    monkeypatch.setattr(Gateway, "channel", lambda self: nullcontext())
    monkeypatch.setattr(
        Gateway,
        "supervisor_ocsf_events",
        lambda self, box: [
            record(x) for x in (tmp_path / "logs").read_text().splitlines() if "[OCSF" in x
        ],
    )
    monkeypatch.setattr(HelperProfile, "build", lambda self: setattr(self, "dir", tmp_path))
    monkeypatch.setattr(HelperProfile, "agent_turn", turn)
    monkeypatch.setattr(HelperProfile, "sandboxes", lambda self: case.boxes)

    class Stub:
        def ListSandboxes(self, query, timeout):
            return SimpleNamespace(
                sandboxes=[
                    SimpleNamespace(
                        metadata=SimpleNamespace(name=name),
                        status=SimpleNamespace(phase=case.phase),
                    )
                    for names in case.boxes.values()
                    for name in names
                    if not (tmp_path / ("deleted-" + name)).exists()
                ],
                next_page_token="",
            )

        def GetSandboxConfig(self, query, timeout):
            return sb.GetSandboxConfigResponse(
                version=3,
                configuration_admitted=True,
                policy_source=sb.POLICY_SOURCE_SANDBOX,
                policy=sb.SandboxPolicy(version=1),
            )

        def GetDraftPolicy(self, query, timeout):
            return SimpleNamespace(chunks=[])

        def UpdateConfig(self, query, timeout):
            gw = case.env.gateway
            with closing(Ledger(case.path)) as ledger:
                row = DECISION | {"matched_rule_id": "p-2", "ledger_revision": ledger.revision}
            with gw.decisions_since[0].open("a") as stream:
                print(json.dumps(row), file=stream)
            for src, dest in (
                ("gateway.log.txt", "gateway.log"),
                ("gateway-ocsf.jsonl", "gateway-ocsf.jsonl"),
            ):
                (gw.state / dest).write_bytes((FIXTURES / "gateway" / src).read_bytes())
            error = grpc.RpcError()
            error.code = lambda: grpc.StatusCode.PERMISSION_DENIED
            raise error

    monkeypatch.setattr(rpc, "OpenShellStub", lambda channel: Stub())
    real_settle = settle.for_gateway
    monkeypatch.setattr(settle, "for_gateway", lambda *a, **kw: real_settle(*a, **kw, interval=0))
    monkeypatch.setattr("services.workshop.live_facts.time", SimpleNamespace(sleep=lambda _: None))
    review = secrets.token_urlsafe()
    draft = Shown("chunk", review, "GET", DIGEST, None, JOB["picture_path"])
    monkeypatch.setattr(
        Approver, "pending", lambda self, box: [] if case.approved.is_set() else [draft]
    )

    def approve(self, box, chunk, digest, path):
        assert (chunk, digest, path) == ("chunk", DIGEST, JOB["picture_path"])
        case.approved.set()
        return Approved(2)

    monkeypatch.setattr(Approver, "approve", approve)
    case.env = LiveEnvironment("room", path, settings)
    case.env.sandbox_removal_wait = 0.0  # fake gateways answer at once
    yield case
    for file in path.parent.rglob("*"):
        if file.suffix in {".json", ".jsonl", ".txt", ".log"}:
            data = file.read_bytes()
            if private.encode() in data or review.encode() in data or PNG in data:
                pytest.fail("Private data in evidence")


def queue(case, template="globe-v1"):
    with closing(Ledger(case.path)) as ledger:
        version = ledger.queue(template, [DIGEST], ledger.revision)
    return CardRequest(version, HELPER, template, ASSET, DIGEST)


def test_initial_counter_error_has_a_private_summary(stack, monkeypatch):
    from services.broker.origin import OriginError

    env = stack.env
    env.boot()
    try:
        monkeypatch.setattr(OriginAdmin, "counters", Mock(side_effect=OriginError("no reply")))
        outcome = env.make_card(queue(stack), lambda _: pytest.fail("unexpected approval"))
        assert outcome.error == "card_failed"
        summary = json.loads((Path(outcome.attempt) / "summary.json").read_bytes())
        assert summary["errors"] == ["OriginError: no reply"]
    finally:
        env.teardown()


@pytest.mark.parametrize("failure", ["timeout", "exec"])
def test_failed_card_keeps_attempt_and_evidence(stack, failure):
    env = stack.env
    env.boot()
    job = queue(stack)
    seen = []

    def interrupt(*args):
        seen.append(env.attempts.get(HELPER))
        raise TimeoutError if failure == "timeout" else OSError

    if failure == "timeout":
        env.profiles[HELPER].agent_turn = interrupt
    else:
        env.gateway.exec = interrupt
    outcome = env.make_card(job, lambda _: Decision(False, "test-fixture:no"))
    attempt = Path(outcome.attempt)
    assert outcome.error == "card_failed"
    assert seen == [attempt] and env.attempts[HELPER] == attempt
    assert json.loads((attempt / "job.json").read_bytes())["job_id"] == f"card-{job.version}"
    assert (attempt / "sandbox-logs.txt").read_text().strip()
    assert json.loads((attempt / "ocsf-events.json").read_bytes())
    summary = json.loads((attempt / "summary.json").read_bytes())
    assert summary["errors"] and summary["ledger_version"] == job.version
    env.teardown()


@pytest.mark.parametrize(
    "case", ["no_download", "no_allow_log", "download", "unreadable", "later_failure"]
)
def test_take_back_after_failed_card(stack, tmp_path, case):
    env = stack.env
    helpers = env.boot()
    if case == "later_failure":
        first = env.make_card(queue(stack), lambda _: Decision(True, "test-fixture:yes"))
        assert first.card_bytes
    if case in ("no_download", "no_allow_log"):
        (tmp_path / "logs").write_text(INITIAL + "\n")

    def timeout(*args):
        if case != "no_download":
            stack.reads += 1
        raise TimeoutError

    job = queue(stack, "foil-v1")
    env.profiles[HELPER].agent_turn = timeout
    outcome = env.make_card(job, lambda _: Decision(False, "test-fixture:no"))
    assert outcome.error == "card_failed"
    if case == "unreadable":
        (Path(outcome.attempt) / "summary.json").write_text("{")
    out = env.take_back(DIGEST, ASSET, helpers)
    events = [row["event"] for row in out.events]
    probes = [cmd for cmd in stack.calls() if WORKER in cmd]
    assert probes and all(f"card-{job.version}" in cmd for cmd in probes)
    assert "card.rebuilt" not in events
    if case != "unreadable":
        rows = [r for r in out.events if r["event"] == "card.replacement_verified"]
        assert rows
        evidence = rows[-1]["evidence"]
        assert evidence["failed_originals"] == [job.version]
        rebuilt = env.rebuild(DIGEST, out.revision)
        replacement = next(item for item in rebuilt if item.replaces == job.version)
        assert replacement.card_bytes and replacement.version in evidence["verified_replacements"]
    if case in ("no_allow_log", "unreadable"):
        assert "download.not_cut" in events and out.status == "incomplete"
        assert stack.app._path(ASSET).exists()
        if case == "unreadable":
            assert {"fetch.could_not_check", "regrant.could_not_check", "card.not_rebuilt"} <= set(
                events
            )
    else:
        # no_download: the origin served nothing, so nothing was open. The photo is gone and
        # the card was rebuilt. "Not stopped" would accuse a download that never happened.
        assert "download.none_open" in events and out.status == "complete"
    env.teardown()


def test_a_take_back_that_stopped_a_card_before_its_plan_still_proves_the_fetch(stack, tmp_path):
    # Daily live visit, 2026-12-21: the visitor took the picture back right after the
    # grant. Each card stopped before the intake held its plan, and the worker sends no
    # request without one. So the host's fetch found no denial and the receipt said
    # "incomplete", although the policy in force denied the picture.
    env = stack.env
    helpers = env.boot()
    (tmp_path / "logs").write_text(INITIAL + "\n")
    job = queue(stack, "foil-v1")
    env.intake.register = Mock(side_effect=RunError("The workshop job or its sandbox changed."))
    outcome = env.make_card(job, lambda _: Decision(False, "test-fixture:no"))
    del env.intake.register
    assert outcome.error == "card_failed"
    assert f"card-{job.version}" not in env.intake.jobs
    real_exec = env.gateway.exec
    plans = []

    def worker(box, *cmd, **kwargs):
        if cmd[:1] != (WORKER,):
            return real_exec(box, *cmd, **kwargs)
        # Like the real worker: ask the intake for the plan, and stop without one.
        try:
            path = f"/intake/{cmd[1]}/plan"
            plans.append(request(env.intake, "GET", path, 200, HTTP_X_SANDBOX_ID=NODE))
        except AssertionError:
            return subprocess.CompletedProcess([], 5, "NO_PLAN", "")
        return real_exec(box, *cmd, **kwargs)

    env.gateway.exec = worker
    out = env.take_back(DIGEST, ASSET, helpers)
    events = [row["event"] for row in out.events]
    assert plans and all(p["picture_path"] == JOB["picture_path"] for p in plans)
    assert "fetch.denied" in events and "fetch.could_not_check" not in events
    assert out.status == "complete"
    env.teardown()


@pytest.mark.parametrize("moment", ["during the card", "between two cards", "after the card"])
def test_an_origin_restart_stops_a_complete_receipt(stack, moment):
    env = stack.env
    helpers = env.boot()

    def decide(_):
        if moment == "during the card":
            stack.origin_run = "b" * 32
        return Decision(True, "test-fixture:yes")

    assert env.make_card(queue(stack), decide).card_bytes
    stack.origin_run = "b" * 32
    if moment == "between two cards":
        env.make_card(queue(stack, "foil-v1"), decide)
    out = env.take_back(DIGEST, ASSET, helpers)
    names = [row["event"] for row in out.events]
    assert out.status == "incomplete" and "download.none_open" not in names
    assert "picture.purged" not in names
    env.teardown()


def test_a_take_back_before_the_first_read_can_still_complete(stack):
    # The first card may be working while the visitor already takes the picture back.
    env = stack.env
    helpers = env.boot()
    assert env.make_card(queue(stack), lambda _: Decision(True, "test-fixture:yes")).card_bytes
    env.origin_runs.clear()
    assert env.take_back(DIGEST, ASSET, helpers).status == "complete"
    env.teardown()


def test_a_take_back_goes_on_when_the_origin_cannot_be_read(stack, monkeypatch):
    from services.broker.origin import OriginError

    env = stack.env
    helpers = env.boot()
    assert env.make_card(queue(stack), lambda _: Decision(True, "test-fixture:yes")).card_bytes
    env.origin_runs.clear()
    monkeypatch.setattr(OriginAdmin, "counters", Mock(side_effect=OriginError("no reply")))
    out = env.take_back(DIGEST, ASSET, helpers)
    assert out.status == "incomplete"
    assert "policy.loaded" in [row["event"] for row in out.events]
    env.teardown()


def test_a_retry_after_the_picture_is_deleted_remembers_its_size(stack, monkeypatch):
    from services.workshop import live as module

    env = stack.env
    helpers = env.boot()
    assert env.make_card(queue(stack), lambda _: Decision(True, "test-fixture:yes")).card_bytes
    sizes = []
    real = module.LiveFacts
    monkeypatch.setattr(module, "LiveFacts", lambda *a, **k: sizes.append(a[4]) or real(*a, **k))
    size = stack.app._path(ASSET).stat().st_size
    assert env.take_back(DIGEST, ASSET, helpers).status == "complete"
    assert not stack.app._path(ASSET).exists()
    env.take_back(DIGEST, ASSET, helpers)
    assert size > 0 and sizes == [size, size]
    env.teardown()


def test_take_back_can_end_the_turn_of_the_helper_it_checks(stack, monkeypatch):
    env = stack.env
    helpers = env.boot()
    assert env.make_card(queue(stack), lambda _: Decision(True, "test-fixture:yes")).card_bytes
    assert env._runner(HELPER, None, None).warm_turn is env.warm_turns[HELPER] != {}
    stop = Mock()
    monkeypatch.setattr(env.profiles[HELPER], "stop_turn", stop)
    cut = LiveFacts.cut

    def impatient(facts, helper):
        facts.stop_turn(helper.helper_id)
        return cut(facts, helper)

    monkeypatch.setattr(LiveFacts, "cut", impatient)
    assert env.take_back(DIGEST, ASSET, helpers).status == "complete"
    stop.assert_called_once_with()
    env.teardown()


def test_take_back_tells_every_helper_plugin_after_the_origin_closes(stack, monkeypatch):
    env = stack.env
    helpers = env.boot()
    order = []
    close = OriginAdmin.takeback
    monkeypatch.setattr(
        OriginAdmin, "takeback", lambda self, asset: order.append("origin") or close(self, asset)
    )
    monkeypatch.setattr(
        HelperProfile,
        "withdraw",
        lambda self, revision, paths: order.append((self.name, revision, paths)),
    )
    assert env.make_card(queue(stack), lambda _: Decision(True, "test-fixture:yes")).card_bytes
    out = env.take_back(DIGEST, ASSET, helpers)
    names = [env.profiles[helper].name for helper in helpers]
    assert order == ["origin", *((name, out.revision, ["/p/" + ASSET, ASSET]) for name in names)]
    assert out.status == "complete"
    env.teardown()


@pytest.mark.parametrize("error", [ProfileError("private detail"), OSError("private detail")])
def test_a_plugin_that_cannot_be_told_never_stops_the_take_back(stack, monkeypatch, caplog, error):
    # OpenShell is the boundary. The plugin is a second check, so its failure is only logged.
    env = stack.env
    helpers = env.boot()
    monkeypatch.setattr(HelperProfile, "withdraw", Mock(side_effect=error))
    assert env.make_card(queue(stack), lambda _: Decision(True, "test-fixture:yes")).card_bytes
    assert env.take_back(DIGEST, ASSET, helpers).status == "complete"
    lines = [record.getMessage() for record in caplog.records]
    expected = f"Helper plugin not told about the withdrawal ({HELPER}, {type(error).__name__})."
    assert lines.count(expected) == 1 and "private detail" not in caplog.text
    env.teardown()


def test_teardown_keeps_the_plugin_record_of_every_tool_call(stack, tmp_path):
    env = stack.env
    env.boot()
    row = '{"event":"before_tool_call","decision":"allowed"}\n'
    (tmp_path / "tool-calls.jsonl").write_text(row)
    env.teardown()
    kept = stack.path.parent / "tool-calls" / f"{HELPER}.jsonl"
    assert kept.read_text() == row and stat.S_IMODE(kept.stat().st_mode) == 0o600


@pytest.mark.parametrize("step", ["denial", "rebuild"])
def test_later_grant_does_not_move_the_withdrawal_receipt(stack, monkeypatch, step):
    env = stack.env
    helpers = env.boot()
    job = queue(stack)
    assert env.make_card(job, lambda _: Decision(True, "test-fixture:yes")).card_bytes
    observe = getattr(LiveFacts, step)
    accounting = Ledger.accounting
    receipts = []

    def grant_then_observe(facts, helper):
        with closing(Ledger(stack.path)) as ledger:
            ledger.grant(sha256(b"another picture").hexdigest())
        return observe(facts, helper)

    def read(ledger, asset, revision):
        receipts.append(revision)
        return accounting(ledger, asset, revision)

    monkeypatch.setattr(LiveFacts, step, grant_then_observe)
    monkeypatch.setattr(Ledger, "accounting", read)
    out = env.take_back(DIGEST, ASSET, helpers)
    with closing(Ledger(stack.path)) as ledger:
        assert ledger.revision > out.revision
    assert receipts and set(receipts) == {out.revision}
    assert "regrant.refused" in [row["event"] for row in out.events]
    assert out.status == "complete"
    (replacement,) = env.rebuild(DIGEST, out.revision)
    assert replacement.replaces == job.version and replacement.card_bytes
    env.teardown()


@pytest.mark.parametrize("defect", ["no_request", "no_allow", "wrong_hash"])
def test_saved_card_requires_fetch_evidence_and_matching_hash(stack, monkeypatch, defect):
    from dataclasses import replace

    env = stack.env
    env.boot()
    try:
        job = queue(stack)
        make = live_module.HelperRunner.make_card
        results = []
        reads = []
        read_bytes = Path.read_bytes

        def record_read(path):
            reads.append(path)
            return read_bytes(path)

        def alter(runner, *args, **kwargs):
            result = make(runner, *args, **kwargs)
            results.append(result)
            monkeypatch.setattr(Path, "read_bytes", record_read)
            if defect == "no_request":
                return replace(result, requests_before=stack.reads)
            if defect == "no_allow":
                return replace(result, picture_allow_lines=0)
            return replace(result, card_sha256=sha256(b"different").hexdigest())

        monkeypatch.setattr(live_module.HelperRunner, "make_card", alter)
        outcome = env.make_card(job, lambda _: Decision(True, "test-fixture:yes"))
        (original,) = results
        assert not original.errors and original.picture_allow_lines
        assert (
            original.origin["helpers"][HELPER]["requests"] == stack.reads > original.requests_before
        )
        path = Path(original.cards[-1]["path"])
        assert (path in reads) == (defect == "wrong_hash")
        data = read_bytes(path)
        assert data and sha256(data).hexdigest() == original.card_sha256
        assert outcome.fetched == (defect != "no_request")
        assert outcome.error == "card_failed" and outcome.card_bytes is None
    finally:
        env.teardown()


def test_complete_run(stack):
    env = stack.env
    helpers = env.boot()
    assert helpers == [HELPER]
    shown = []

    def decide(draft):
        shown.append(draft)
        return Decision(True, "test-fixture:workshop")

    for template in ("globe-v1", "foil-v1"):
        job = queue(stack, template)
        result = env.make_card(job, decide)
        assert result.fetched and result.card_bytes and result.error is None
        with closing(Ledger(stack.path)) as ledger:
            assert ledger.version_digest(job.version) is None
            ledger.render(job.version, lambda _, r=result: r.card_bytes)
            ledger.collect(job.version)
            if template == "globe-v1":
                ledger.send(job.version, ledger.authorize(job.version, ledger.revision))
    (draft,) = shown
    assert draft.helper == HELPER and draft.shown_sha256 == DIGEST
    assert draft.binary == WORKER and draft.request_id != "chunk"
    assert env.render_plain("tag-v1") == render(approved_recipe("tag-v1"))
    out = env.take_back(DIGEST, ASSET, helpers)
    assert check_order(out.events, helpers) == []
    names = [e["event"] for e in out.events]
    assert out.status == "complete", names
    assert (
        names.index("download.none_open")
        < names.index("fetch.denied")
        < names.index("regrant.refused")
        < names.index("card.rebuilt")
        < names.index("quarantine.settled")
        < names.index("picture.purged")
    )
    assert not stack.app._path(ASSET).exists()
    (rebuilt,) = env.rebuild(DIGEST, out.revision)
    vectors = json.loads(Path("crates/card-core/tests/vectors/cases.json").read_text())
    [foil] = [v for v in vectors if v["name"] == "bundle-foil-v1"]
    with Image.open(BytesIO(rebuilt.card_bytes)) as image:
        assert sha256(image.tobytes()).hexdigest() == foil["sha256"]
    env.delivered.clear()
    assert env.rebuild(DIGEST, out.revision) == [rebuilt]
    with closing(Ledger(stack.path)) as ledger:
        assert len(ledger.releases()) == 2
    assert env.teardown()["sandboxes_deleted"] == ["box-helper-1"]
    assert not env.teardown()["sandboxes_deleted"]
    stack.server.shutdown.assert_called_once()
    stack.server.server_close.assert_called_once()
    calls = stack.calls()
    assert calls[0][-1] == "warm"
    turns = [i for i, c in enumerate(calls) if "card" in c]
    assert len(turns) == 2
    before, after = [i for i, c in enumerate(calls) if c[0] == "logs" and i > turns[-1]][1:3]
    push = next(i for i, c in enumerate(calls) if c[:2] == ["policy", "set"])
    probe = next(i for i, c in enumerate(calls) if WORKER in c)
    delete = next(i for i, c in enumerate(calls) if c[:2] == ["sandbox", "delete"])
    assert turns[-1] < before < push < after < probe < delete
    assert not list(stack.path.parent.rglob("*.png"))


def test_a_failed_start_stops_a_turn_that_begins_after_the_stop(stack, monkeypatch):
    # Helper 2 passes the "did another helper fail" check, then helper 1 fails and asks
    # every turn to stop. Helper 2's turn only begins after that and clears the stop, as
    # HelperProfile.run does. Boot must still end promptly instead of waiting out the turn.
    monkeypatch.setenv("SAY_UNCHEESE_HELPER_COUNT", "2")
    stack.env = LiveEnvironment("room", stack.path, LiveSettings.from_env())
    peer_waiting = Event()

    def turn(profile, session, *args):
        if session.endswith("1"):
            assert peer_waiting.wait(10)
            raise OSError("interrupted")
        peer_waiting.set()
        assert profile._stop.wait(10)  # Helper 1's stop has landed.
        profile._stop.clear()  # The turn starts now and clears it.
        if profile._stop.wait(10):
            raise OSError("stopped")
        raise AssertionError("the stop was lost")

    monkeypatch.setattr(HelperProfile, "agent_turn", turn)
    start = time.monotonic()
    with pytest.raises(OSError, match="interrupted"):
        stack.env.boot()
    assert time.monotonic() - start < 5


@pytest.mark.parametrize(
    "failure", ["gateway", "profile", "listener", "first", "second", "card", "push"]
)
def test_cleanup_after_failure(stack, monkeypatch, tmp_path, failure):
    def fail(*a, **kw):
        raise OSError("interrupted")

    if failure == "gateway":
        monkeypatch.setattr(Gateway, "start", fail)
    if failure == "profile":
        monkeypatch.setattr(HelperProfile, "build", fail)
    if failure == "listener":
        monkeypatch.setattr("services.workshop.live.make_server", fail)
    if failure in ("first", "second"):
        monkeypatch.setenv("SAY_UNCHEESE_HELPER_COUNT", "2")
        stack.env = LiveEnvironment("room", stack.path, LiveSettings.from_env())
        original = HelperProfile.agent_turn
        other_done = Event()

        def interrupt(profile, session, *args):
            if session.endswith("2" if failure == "second" else "1"):
                # The helpers start at the same time. Fail only after the other helper's
                # first turn is over, so that helper is always bound when boot stops.
                assert other_done.wait(30)
                fail()
            try:
                return original(profile, session, *args)
            finally:
                other_done.set()

        monkeypatch.setattr(HelperProfile, "agent_turn", interrupt)
    env = stack.env
    if failure in ("card", "push"):
        env.boot()
        if failure == "card":
            monkeypatch.setattr(HelperProfile, "agent_turn", fail)
            outcome = env.make_card(queue(stack), lambda _: Decision(False, "test-fixture:no"))
            assert outcome.error and not outcome.card_bytes
        else:
            (tmp_path / "fail").write_text("policy set")
            with pytest.raises(GatewayError):
                env.take_back(DIGEST, ASSET, [HELPER])
    else:
        with pytest.raises(OSError) as error:
            env.boot()
        if failure in ("first", "second"):
            other = "helper-2" if failure == "first" else HELPER
            assert isinstance(error.value, PartialBoot) and error.value.helpers == [other]
    report = env.teardown()
    expected = ["box-helper-1"] if failure in ("second", "card", "push") else []
    assert report["sandboxes_deleted"] == (["box-helper-2"] if failure == "first" else expected)
    assert not env.teardown()["sandboxes_deleted"]
    assert stack.server.server_close.call_count == int(stack.server.serve_forever.called)


@pytest.mark.parametrize("step", ["Ledger", "HelperRunner.warm", "second warm"])
def test_boot_interrupt_closes_both_listeners(stack, monkeypatch, step):
    from dataclasses import replace

    env = LiveEnvironment("room", stack.path, replace(stack.settings, helper_count=2))
    interrupt = KeyboardInterrupt()
    if step == "second warm":
        warm = Mock(side_effect=[("box-1", NODE, {}), interrupt])
        monkeypatch.setattr("services.workshop.live.HelperRunner.warm", warm)
    else:
        monkeypatch.setattr(f"services.workshop.live.{step}", Mock(side_effect=interrupt))

    # Real descriptors and threads, without opening a port.
    with socket.socket() as intake, socket.socket() as proxy:
        assert intake.fileno() >= 0 and proxy.fileno() >= 0
        stack.server.server_close.side_effect = intake.close
        stack.proxy_server.server_close.side_effect = proxy.close
        try:
            with pytest.raises(KeyboardInterrupt) as caught:
                env.boot()
            assert caught.value is interrupt
            assert not env.thread.is_alive() and not env.proxy_thread.is_alive()
            assert intake.fileno() == proxy.fileno() == -1
            for server in (stack.server, stack.proxy_server):
                server.serve_forever.assert_called_once()
                server.shutdown.assert_called_once()
                server.server_close.assert_called_once()
        finally:
            env.teardown()


def test_shutdown_error_still_closes_both_sockets(stack):
    env = stack.env
    stop = stack.server.shutdown.side_effect

    def stop_then_fail():
        stop()
        raise OSError("shutdown failed")

    with socket.socket() as intake, socket.socket() as proxy:
        stack.server.server_close.side_effect = intake.close
        stack.proxy_server.server_close.side_effect = proxy.close
        env.boot()
        stack.server.shutdown.side_effect = stop_then_fail
        try:
            with pytest.raises(GatewayError, match="intake shutdown"):
                env.teardown()
            assert intake.fileno() == proxy.fileno() == -1
            assert not env.thread.is_alive() and not env.proxy_thread.is_alive()
        finally:
            stack.server.shutdown.side_effect = stop
            env.teardown()


def test_cleanup_interrupt_keeps_boot_error_and_stops_proxy(stack, monkeypatch):
    error = OSError("ledger failed")
    monkeypatch.setattr("services.workshop.live.Ledger", Mock(side_effect=error))
    stack.server.server_close.side_effect = [SystemExit(), None]
    try:
        with pytest.raises(OSError) as caught:
            stack.env.boot()
        assert caught.value is error
        assert any("intake shutdown (SystemExit)" in note for note in error.__notes__)
        assert not stack.env.proxy_thread.is_alive()
        stack.proxy_server.server_close.assert_called_once()
    finally:
        stack.env.teardown()


def test_busy_proxy_port_survives_cleanup_failure(stack):
    stack.listen.side_effect = [stack.server, OSError(errno.EADDRINUSE, "Address in use")]
    stack.server.server_close.side_effect = [OSError("close failed"), None]
    try:
        with pytest.raises(OSError, match="SAY_UNCHEESE_MODEL_PROXY_PORT") as caught:
            stack.env.boot()
        assert caught.value.errno == errno.EADDRINUSE
        assert any("intake shutdown (OSError)" in note for note in caught.value.__notes__)
        assert not stack.env.thread.is_alive()
    finally:
        stack.env.teardown()


def test_busy_proxy_port_stops_boot(stack):
    env = stack.env
    port = env.settings.model_proxy_port
    stack.listen.side_effect = [stack.server, OSError(errno.EADDRINUSE, "Address in use")]
    try:
        with pytest.raises(OSError) as error:
            env.boot()
        assert stack.listen.call_args.args[:3] == ("127.0.0.1", port, env.proxy)
        stack.server.shutdown.assert_called_once()
        stack.server.server_close.assert_called_once()
        assert not env.thread.is_alive() and env.server is None
        assert env.proxy_thread is None and env.proxy_server is None
        assert env.gateway.proc is None and not env.profiles
        assert error.value.errno == errno.EADDRINUSE
        assert "SAY_UNCHEESE_MODEL_PROXY_PORT" in str(error.value)
        assert str(port) in str(error.value)
    finally:
        env.teardown()


def test_boot_names_the_gateway_start_and_listener_steps(stack, monkeypatch):
    env = stack.env
    env.gateway.start = Mock(side_effect=GatewayError("gateway not ready after 60 s"))
    with pytest.raises(GatewayError) as failure:
        env.boot()
    assert failure.value.boot_step == "gateway start"
    env.gateway.start = Mock()
    monkeypatch.setattr(env, "_start_listeners", Mock(side_effect=OSError(errno.EADDRINUSE, "x")))
    monkeypatch.setattr(env, "teardown", Mock())
    with pytest.raises(OSError) as failure:
        env.boot()
    assert failure.value.boot_step == "listeners"


@pytest.mark.parametrize(
    "step",
    [
        "Ledger",
        "HelperProfile",
        "HelperProfile.build",
        "HelperRunner",
        "Attempt",
        "HelperRunner.warm",
        "second warm",
        "shared sandbox",
    ],
)
def test_boot_failure_closes_proxy(stack, monkeypatch, step):
    from dataclasses import replace

    from services.workshop import live

    env = LiveEnvironment("room", stack.path, replace(stack.settings, helper_count=2))
    error = OSError("boot interrupted")
    partial = step in ("second warm", "shared sandbox")
    if partial:
        first = ("box-1", NODE, {})
        started = Event()

        def warm(runner, session, attempt):
            if step == "second warm" and session.endswith("2"):
                assert started.wait(3)
                raise error
            started.set()
            return first

        monkeypatch.setattr(live.HelperRunner, "warm", warm)
    else:
        monkeypatch.setattr(f"services.workshop.live.{step}", Mock(side_effect=error))
    try:
        with pytest.raises(PartialBoot if partial else OSError) as failure:
            env.boot()
        if partial:
            assert failure.value.helpers == [HELPER]
            if step == "shared sandbox":
                assert isinstance(failure.value.__cause__, GatewayError)
            else:
                assert failure.value.__cause__ is error
            assert failure.value.__cause__.boot_step == "warm helper-2"
        else:
            assert failure.value is error
            # Both helpers fail here, and either one can be the first.
            name = {"Ledger": "ledger", "HelperRunner.warm": "warm"}.get(step, "profile")
            assert error.boot_step in (name, f"{name} helper-1", f"{name} helper-2")
        stack.proxy_server.serve_forever.assert_called_once()
        stack.proxy_server.shutdown.assert_called_once()
        stack.proxy_server.server_close.assert_called_once()
        assert not env.proxy_thread.is_alive() and env.proxy_server is None
        assert not env.thread.is_alive() and env.server is None
    finally:
        env.teardown()
    stack.proxy_server.server_close.assert_called_once()


@pytest.mark.parametrize("failure", ["delete", "stop", "intake"])
def test_teardown_reports_failures_and_retries_only_unfinished_steps(stack, tmp_path, failure):
    env = stack.env
    env.boot()
    gw = env.gateway
    gw.sandboxes.append("other")
    stop = gw.stop
    gw.stop = Mock(wraps=stop)
    expected = []
    if failure == "delete":
        (tmp_path / "fail").write_text("sandbox delete box-helper-1")
        expected.append("delete box-helper-1")
    if failure == "stop":
        gw.stop.side_effect = OSError
        expected.append("gateway stop")
    if failure == "intake":
        stack.server.server_close.side_effect = [OSError(), None]
        expected.append("intake")

    with pytest.raises(GatewayError) as caught:
        env.teardown()
    for step in expected:
        assert step in str(caught.value)
    assert ["sandbox", "delete", "other"] in stack.calls()
    if failure == "delete":
        assert gw.sandboxes == ["box-helper-1"] and gw.state is not None
        (tmp_path / "fail").unlink()
    else:
        gw.stop.assert_called_once()
    gw.stop.side_effect = None
    env.teardown()
    assert stack.calls().count(["sandbox", "delete", "other"]) == 1
    assert stack.calls().count(["sandbox", "delete", "box-helper-1"]) == (
        2 if failure == "delete" else 1
    )
    assert gw.stop.call_count == (2 if failure == "stop" else 1)
    assert gw.proc is gw._guard is gw.state is None


@pytest.mark.parametrize("gateway", ["answers", "fails", "partial"])
def test_teardown_asks_the_gateway_when_a_helper_list_fails(stack, monkeypatch, gateway):
    env = stack.env
    env.boot()
    gw = env.gateway
    gw.stop = Mock(wraps=gw.stop)
    gw.sandboxes.clear()
    env.profiles[HELPER].sandboxes = Mock(side_effect=TimeoutError)
    (env.profiles[HELPER].dir / "tool-calls.jsonl").write_text("{}\n")
    if gateway != "answers":
        answer = Mock(side_effect=OSError) if gateway == "fails" else Mock(return_value=None)
        with monkeypatch.context() as patch:
            patch.setattr(env, "_listed", answer)
            with pytest.raises(GatewayError, match="sandbox discovery"):
                env.teardown()
        # Nobody named the sandbox yet, so the gateway must stay up for the next try.
        gw.stop.assert_not_called()
    env.teardown()
    assert (env.root / "tool-calls" / f"{HELPER}.jsonl").read_text() == "{}\n"
    assert stack.calls().count(["sandbox", "delete", "box-helper-1"]) == 1
    assert not env.profiles and gw.state is None
    gw.stop.assert_called_once()


@pytest.mark.parametrize("lost", [False, True])
def test_teardown_verifies_deletion_and_retains_both_errors(stack, monkeypatch, lost):
    env = stack.env
    env.boot()
    gw = env.gateway
    run = gw.run

    def delete(*args, **kwargs):
        if lost and args[:2] == ("sandbox", "delete"):
            raise TimeoutError
        return run(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(gw, "run", delete)
        patch.setattr(env, "_sandbox_gone", Mock(side_effect=OSError))
        with pytest.raises(GatewayError) as caught:
            env.teardown()
        message = str(caught.value)
        if lost:
            assert message.index("TimeoutError") < message.index("OSError")
        assert "verify box-helper-1 (OSError)" in message
        assert gw.sandboxes == ["box-helper-1"]
    assert env.teardown()["sandboxes_deleted"] == ["box-helper-1"]
    assert gw.state is None


def test_teardown_waits_for_an_asynchronous_sandbox_removal(stack, monkeypatch):
    # su-worker, MD02 on a29699d: right after "sandbox delete" the gateway still listed
    # the sandbox, teardown never stopped the gateway, and its port blocked the next boot.
    env = stack.env
    env.boot()
    env.sandbox_removal_wait = 30.0
    answers = iter([False, False, True])
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(env, "_sandbox_gone", lambda name, timeout: next(answers))
    # Replace the name in this module only. Other threads and subprocess waits sleep too.
    fake = SimpleNamespace(
        monotonic=lambda: clock.now, sleep=lambda s: setattr(clock, "now", clock.now + s)
    )
    monkeypatch.setattr(live_module, "time", fake)
    report = env.teardown()
    assert report["sandboxes_deleted"] == ["box-helper-1"]
    assert env.gateway.state is None
    assert 0 < clock.now < 30


def test_teardown_gives_up_on_removal_at_the_deadline(stack, monkeypatch):
    env = stack.env
    env.boot()
    env.sandbox_removal_wait = 45.0
    clock = SimpleNamespace(now=0.0)
    # Replace the name in this module only. Other threads and subprocess waits sleep too.
    fake = SimpleNamespace(
        monotonic=lambda: clock.now, sleep=lambda s: setattr(clock, "now", clock.now + s)
    )
    monkeypatch.setattr(live_module, "time", fake)
    with monkeypatch.context() as patch:
        checks = []

        def slow(name, timeout):
            checks.append(timeout)
            clock.now += timeout
            return False

        patch.setattr(env, "_sandbox_gone", slow)
        with pytest.raises(GatewayError, match="verify box-helper-1"):
            env.teardown()
    # A gateway that answers only at each call's timeout still ends the wait in time.
    assert 45 <= clock.now <= 46
    assert checks[0] == 30.0 and all(1.0 <= c <= 30.0 for c in checks)
    assert env.gateway.sandboxes == ["box-helper-1"]
    assert env.gateway.state is not None
    assert env.teardown()["sandboxes_deleted"] == ["box-helper-1"]


def test_teardown_counts_a_lost_delete_reply_only_when_sandbox_is_gone(stack, tmp_path):
    env = stack.env
    env.boot()
    stack.boxes.clear()
    (tmp_path / "fail").write_text("sandbox delete")
    assert env.teardown()["sandboxes_deleted"] == ["box-helper-1"]
    assert not env.teardown()["sandboxes_deleted"]


def test_teardown_reports_stop_errors_after_gateway_exits(stack, tmp_path):
    env = stack.env
    env.boot()
    (tmp_path / "fail").write_text("settings delete")
    env.gateway.stop = Mock(wraps=env.gateway.stop)
    with pytest.raises(GatewayError, match="settings delete"):
        env.teardown()
    env.teardown()
    env.gateway.stop.assert_called_once()


@pytest.mark.parametrize(
    "route,local,hosted,expected",
    [
        (None, None, None, "ollama/granite4:small-h"),
        ("ollama", "custom", "unused", "ollama/custom"),
        ("requesty", "unused", None, "requesty/fireworks/nemotron-3-ultra-nvfp4"),
        ("requesty", "unused", "", "requesty/fireworks/nemotron-3-ultra-nvfp4"),
        ("requesty", "unused", "provider/custom", "requesty/provider/custom"),
    ],
)
def test_model_route_reaches_helper(stack, monkeypatch, route, local, hosted, expected):
    monkeypatch.setenv("REQUESTY_API_KEY", secrets.token_hex())
    for name, value in (
        ("SAY_UNCHEESE_MODEL_ROUTE", route),
        ("SAY_UNCHEESE_LOCAL_MODEL", local),
        ("SAY_UNCHEESE_HOSTED_MODEL", hosted),
    ):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    settings = LiveSettings.from_env()
    env = LiveEnvironment("room", stack.path, settings)
    try:
        env.boot()
        assert env.profiles[HELPER].model.model_id == expected
        assert env.profiles[HELPER].model == settings.model_route
        assert env.profiles[HELPER].proxy_port == settings.model_proxy_port
    finally:
        env.teardown()


@pytest.mark.parametrize("route", ["", "other"])
def test_invalid_model_route_fails_at_startup(stack, monkeypatch, route):
    monkeypatch.setenv("SAY_UNCHEESE_MODEL_ROUTE", route)
    with pytest.raises(ValueError, match="SAY_UNCHEESE_MODEL_ROUTE.*ollama.*requesty"):
        LiveSettings.from_env()


@pytest.mark.parametrize("key", [None, "", "  \t"])
def test_hosted_route_without_a_key_fails_before_any_start(stack, monkeypatch, key):
    monkeypatch.setenv("SAY_UNCHEESE_MODEL_ROUTE", "requesty")
    monkeypatch.delenv("REQUESTY_API_KEY", raising=False)
    if key is not None:
        monkeypatch.setenv("REQUESTY_API_KEY", key)
    with pytest.raises(ValueError, match="^Missing REQUESTY_API_KEY: the requesty route"):
        LiveSettings.from_env()
    monkeypatch.setenv("REQUESTY_API_KEY", secrets.token_hex())
    settings = LiveSettings.from_env()
    monkeypatch.setenv("REQUESTY_API_KEY", key or "")
    env = LiveEnvironment("room", stack.path, settings)
    env.gateway.start = Mock(side_effect=AssertionError("gateway started"))
    with pytest.raises(ProfileError, match="^Missing REQUESTY_API_KEY$") as missing:
        env.boot()
    assert missing.value.boot_step == "model key"
    env.gateway.start.assert_not_called()
    stack.listen.assert_not_called()


def test_model_route_key_cannot_double_as_picture_token(stack, monkeypatch):
    monkeypatch.setenv("SAY_UNCHEESE_MODEL_ROUTE", "requesty")
    monkeypatch.setenv("SAY_UNCHEESE_PICTURE_TOKEN_ENV", "REQUESTY_API_KEY")
    monkeypatch.setenv("REQUESTY_API_KEY", secrets.token_hex())
    with pytest.raises(ValueError, match="SAY_UNCHEESE_PICTURE_TOKEN_ENV"):
        LiveSettings.from_env()


def test_live_cli_does_not_inherit_deploy_settings(stack, monkeypatch):
    monkeypatch.setenv("SOME_DEPLOY_SECRET", "present")
    stack.env.boot()
    try:
        if "SOME_DEPLOY_SECRET" in stack.env.profiles[HELPER].env():
            pytest.fail("Live child inherited the deployment setting")
    finally:
        stack.env.teardown()


@pytest.mark.parametrize("child", ["gateway", "profile", "docker", "zstd"])
def test_child_environment_is_allowlisted(monkeypatch, tmp_path, child):
    monkeypatch.setenv("SOME_DEPLOY_SECRET", "present")
    monkeypatch.setenv("LC_PRIVATE", "present")
    monkeypatch.setenv("DOCKER_CONTEXT", "test")
    monkeypatch.setenv("DOCKER_PASSWORD", "synthetic")
    monkeypatch.setenv("DOCKER_AUTH_CONFIG", "synthetic")
    monkeypatch.setenv("LC_TIME", "C")
    monkeypatch.setenv("OPENCLAW_BIN", str(tmp_path / "openclaw"))
    monkeypatch.setenv("OPENSHELL_GATEWAY", "unrelated")
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    gw = Gateway()
    gw.state = tmp_path
    profile = HelperProfile(gw, ollama_route(), "image", tmp_path / "base")
    profile.dir = tmp_path
    run = Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))
    monkeypatch.setattr(subprocess, "run", run)
    if child == "zstd":
        run = MagicMock()
        run.return_value.__enter__.return_value.stdout.read.return_value = b""
        monkeypatch.setattr(subprocess, "Popen", run)
        _unpack_capped(b"")
    elif child == "docker":
        gw.sandboxes.append("box")
        run.return_value.stdout = "container"
        gw.supervisor_ocsf_events("box")
        assert [call.args[0][1] for call in run.call_args_list] == ["ps", "ps", "logs"]
    elif child == "profile":
        profile.run("sandbox", "list")
    else:
        gw.run("status")
    assert run.called
    for call in run.call_args_list:
        values = call.kwargs.get("env")
        if values is None:
            pytest.fail("Child inherits the parent environment")
        forbidden = {
            "SOME_DEPLOY_SECRET",
            "LC_PRIVATE",
            "DOCKER_PASSWORD",
            "DOCKER_AUTH_CONFIG",
            "PRIVATE_ADMIN",
            "SAY_UNCHEESE_SESSION_KEY",
            "OPENSHELL_GATEWAY",
        }
        if forbidden.intersection(values):
            pytest.fail("Unexpected parent setting in child")
        assert values["PATH"] == os.environ["PATH"]
        assert values["DOCKER_CONTEXT"] == "test" and values["LC_TIME"] == "C"
        assert values["TMPDIR"] == str(tmp_path)
        if child in ("gateway", "profile"):
            assert values["HOME"] == str(tmp_path / "home")
            assert values["OPENSHELL_LOCAL_TLS_DIR"].startswith(values["HOME"] + "/")
            assert values["OPENSHELL_TELEMETRY_ENABLED"] == "false"
            assert values["OPENCLAW_BIN"] == str(tmp_path / "openclaw")


@pytest.mark.parametrize("bad", ["missing", "directory", "no_exec", "group", "world", "owner"])
def test_unsafe_gateway_cli_is_refused(stack, monkeypatch, bad):
    cli = stack.settings.gateway_cli
    if bad == "missing":
        cli.unlink()
    elif bad == "directory":
        monkeypatch.setenv("SAY_UNCHEESE_GATEWAY_CLI", str(cli.parent))
    elif bad == "owner":
        original = Path.stat

        def other_owner(path, **kwargs):
            info = original(path, **kwargs)
            if path == cli:
                return SimpleNamespace(st_mode=info.st_mode, st_uid=os.getuid() + 1)
            return info

        monkeypatch.setattr(Path, "stat", other_owner)
    else:
        cli.chmod({"no_exec": 0o600, "group": 0o720, "world": 0o702}[bad])
    with pytest.raises(ValueError, match="GATEWAY_CLI"):
        LiveSettings.from_env()


def test_missing_cli_under_configured_prefix_is_refused(stack, monkeypatch, tmp_path):
    monkeypatch.delenv("SAY_UNCHEESE_GATEWAY_CLI")
    monkeypatch.setenv("OPENSHELL_PREFIX", str(tmp_path / "missing"))
    with pytest.raises(ValueError, match="GATEWAY_CLI"):
        LiveSettings.from_env()


@pytest.mark.parametrize("parent", [False, True])
def test_gateway_cli_rejects_symlink_components(stack, monkeypatch, tmp_path, parent):
    cli = stack.settings.gateway_cli
    link = tmp_path / "alias"
    link.symlink_to(cli.parent if parent else cli)
    monkeypatch.setenv("SAY_UNCHEESE_GATEWAY_CLI", str(link / cli.name if parent else link))
    with pytest.raises(ValueError, match="GATEWAY_CLI"):
        LiveSettings.from_env()


def test_gateway_cli_rejects_symlink_swap_before_boot(stack):
    cli = stack.settings.gateway_cli
    real = cli.rename(cli.with_suffix(".real"))
    cli.symlink_to(real)
    try:
        with pytest.raises(ValueError, match="GATEWAY_CLI"):
            stack.env.boot()
        assert stack.env.gateway.state is None
    finally:
        stack.env.teardown()


def test_gateway_cli_is_rechecked_at_boot(stack):
    stack.settings.gateway_cli.chmod(0o777)
    try:
        with pytest.raises(ValueError, match="GATEWAY_CLI"):
            stack.env.boot()
        assert stack.env.gateway.state is None
    finally:
        stack.env.teardown()


@pytest.mark.parametrize("layout", ["same", "origin_inside", "evidence_inside", "alias"])
def test_overlapping_roots_are_refused(stack, monkeypatch, tmp_path, layout):
    origin = stack.settings.config.origin_root
    evidence = stack.settings.config.evidence_root
    if layout == "same":
        evidence = origin
    elif layout == "origin_inside":
        origin = evidence / "private"
    elif layout == "evidence_inside":
        evidence = origin / "sub" / ".." / "files"
    else:
        alias = tmp_path / "alias"
        alias.symlink_to(origin, target_is_directory=True)
        evidence = alias / "files"
    monkeypatch.setenv("SAY_UNCHEESE_ORIGIN_ROOT", str(origin))
    monkeypatch.setenv("SAY_UNCHEESE_EVIDENCE_ROOT", str(evidence))
    with pytest.raises(ValueError, match="ORIGIN_ROOT.*EVIDENCE_ROOT"):
        LiveSettings.from_env()


@pytest.mark.parametrize("count", ["0", "4", "abc"])
def test_invalid_helper_count(stack, monkeypatch, count):
    monkeypatch.setenv("SAY_UNCHEESE_HELPER_COUNT", count)
    with pytest.raises(ValueError, match="HELPER_COUNT"):
        LiveSettings.from_env()


def test_configured_count_does_not_look_like_partial_boot(stack, monkeypatch):
    env = stack.env
    monkeypatch.setattr(env, "boot", lambda: [HELPER])
    monkeypatch.setattr(env, "make_card", lambda *a: SimpleNamespace(fetched=False, error="failed"))
    with closing(Workshops(stack.settings.config, lambda *_: env, helper_count=1)) as service:
        service.create("room", None)
        service.put_picture("room", PNG)
        service.grant("room")
        service.wait_for_jobs("room", 5)
        assert service.receipt("room")["state"] == "ready"


def test_recovered_room_waits_for_previous_gateway(stack):
    directory = stack.env.intake.root
    directory.mkdir()
    with stack.path.with_name("gateway.lock").open("wb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        recovered = LiveEnvironment("room", stack.path, stack.settings)
        with pytest.raises(GatewayError):
            recovered.teardown()
    stack.sweep.assert_not_called()
    recovered.teardown()
    # The worker that made these containers is gone, and so is its gateway.
    stack.sweep.assert_called_once_with()
    assert not directory.exists()


def test_a_room_without_a_gateway_never_asks_docker(stack):
    LiveEnvironment("room", stack.path, stack.settings).teardown()
    stack.sweep.assert_not_called()


def test_teardown_after_the_gateway_died_frees_the_room(stack, monkeypatch):
    env = stack.env
    env.boot()
    env.intake.root.mkdir(exist_ok=True)
    stack.path.with_name("gateway.lock").touch()
    run = Mock(side_effect=AssertionError("the gateway is gone"))
    monkeypatch.setattr(env.gateway, "run", run)
    env.gateway.proc.returncode = 1
    env.gateway.proc.poll.return_value = 1
    stack.sweep.side_effect = [GatewayError("1 sandbox containers remain."), ["box-1", "box-2"]]
    with pytest.raises(GatewayError, match="gateway lock"):
        env.teardown()
    assert env.intake.root.exists()
    assert env.teardown()["sandboxes_deleted"] == ["box-1", "box-2"]
    run.assert_not_called()
    assert env.gateway.state is None and not env.intake.root.exists()


def test_teardown_with_a_living_gateway_leaves_docker_alone(stack):
    stack.env.boot()
    stack.path.with_name("gateway.lock").touch()
    assert stack.env.teardown()["sandboxes_deleted"] == ["box-helper-1"]
    stack.sweep.assert_not_called()


def test_changed_picture_cannot_run_a_prepared_card(stack, monkeypatch):
    from dataclasses import replace

    env = stack.env
    env.boot()
    try:
        job = replace(queue(stack), asset_sha256=sha256(b"another picture").hexdigest())
        turn = Mock()
        monkeypatch.setattr(env.profiles[HELPER], "agent_turn", turn)
        outcome = env.make_card(job, lambda _: pytest.fail("unexpected approval"))
        assert outcome.error == "card_failed" and outcome.card_bytes is None
        turn.assert_not_called()
        summary = json.loads((Path(outcome.attempt) / "summary.json").read_text())
        assert "workshop job or its sandbox changed" in summary["errors"][0]
    finally:
        env.teardown()


def test_changed_session_cannot_run_a_prepared_card(stack):
    stack.env.boot()
    job = queue(stack)
    stack.boxes["agent:main:helper-1"] = ["different"]
    result = stack.env.make_card(job, lambda _: pytest.fail("unexpected approval"))
    assert result.error and not result.card_bytes
    assert not any("card" in cmd for cmd in stack.calls())
    assert sorted(stack.env.teardown()["sandboxes_deleted"]) == ["box-helper-1", "different"]


def test_overlapping_helpers_use_private_profiles(stack, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from dataclasses import replace
    from functools import partial

    from services.workshop import live

    extensions = tmp_path / "extensions"
    (extensions / "openshell").mkdir(parents=True)
    cli = tmp_path / "openclaw"
    cli.write_text(
        f"#!{sys.executable} -B\n"
        + """
import json, sys, time
from pathlib import Path
assert sys.argv[1] == "--profile"
root = Path.home() / (".openclaw-" + sys.argv[2])
args = sys.argv[3:]
if args[0] == "agent":
    session = args[args.index("--session-key") + 1]
    (root / "session").write_text(session)
    if "Make one card" in Path(args[args.index("--message-file") + 1]).read_text():
        start = time.monotonic()
        time.sleep(0.4)
        (root / "interval").write_text(json.dumps([start, time.monotonic()]))
    print("{}")
elif args[1] == "list":
    session = (root / "session").read_text()
    print(json.dumps({"containers": [dict(backendId="openshell", sessionKey=session,
        containerName="box-" + session.split(":")[-1])]}))
else:
    print(json.dumps({"session": (root / "session").read_text()}))
"""
    )
    cli.chmod(0o700)
    for name, method in stack.profile_methods.items():
        monkeypatch.setattr(HelperProfile, name, method)
    monkeypatch.setattr(
        live, "HelperProfile", partial(HelperProfile, extensions=extensions, openclaw=cli)
    )
    env = LiveEnvironment("room", stack.path, replace(stack.settings, helper_count=2))
    env.gateway.exec = lambda box, *a: subprocess.CompletedProcess([], 0, "a" * 11 + box[-1], "")
    card = tmp_path / "card"
    card.write_bytes(PNG)
    env.intake.cards = lambda job: [dict(path=str(card), card_sha256=DIGEST, photo_sha256=DIGEST)]
    reads = iter(range(8))
    monkeypatch.setattr(
        OriginAdmin,
        "counters",
        lambda *_: {"helpers": {f"helper-{i}": dict(requests=next(reads)) for i in (1, 2)}},
    )
    try:
        helpers = env.boot()
        jobs = [
            replace(queue(stack, recipe), helper=h)
            for h, recipe in zip(helpers, ("globe-v1", "foil-v1"), strict=True)
        ]
        with ThreadPoolExecutor(2) as pool:
            results = list(
                pool.map(lambda j: env.make_card(j, lambda _: Decision(False, "test")), jobs)
            )
        assert all(r.card_bytes == PNG for r in results)
        dirs = [env.profiles[h].dir for h in helpers]
        for helper, folder in zip(helpers, dirs, strict=True):
            session = "agent:main:" + helper
            assert env.profiles[helper].explain(session)["session"] == session
            assert (folder / "extensions/openshell").is_dir()
            assert (folder / "workspace/AGENTS.md").is_file()
        assert len(set(dirs)) == 2
        intervals = [json.loads((d / "interval").read_text()) for d in dirs]
        assert max(a for a, b in intervals) < min(b for a, b in intervals)
    finally:
        env.teardown()
    assert all(not d.exists() for d in dirs)


@pytest.mark.parametrize("value", ["0", "65536", "localhost:8092"])
def test_invalid_model_proxy_port(stack, monkeypatch, value):
    monkeypatch.setenv("SAY_UNCHEESE_MODEL_PROXY_PORT", value)
    with pytest.raises(ValueError, match="MODEL_PROXY_PORT"):
        LiveSettings.from_env()


@pytest.mark.parametrize(
    "setting, prefix",
    [
        ("SAY_UNCHEESE_INTAKE_BIND", "127.0.0.1:"),
        ("SAY_UNCHEESE_GATEWAY_ENDPOINT", "https://127.0.0.1:"),
    ],
)
def test_model_proxy_port_conflict(stack, monkeypatch, setting, prefix):
    monkeypatch.setenv(setting, prefix + "8192")
    monkeypatch.setenv("SAY_UNCHEESE_MODEL_PROXY_PORT", "08192")
    with pytest.raises(ValueError) as error:
        LiveSettings.from_env()
    assert "SAY_UNCHEESE_MODEL_PROXY_PORT" in str(error.value)
    assert setting in str(error.value)


def test_workshop_model_proxy(stack, monkeypatch, tmp_path):
    release = tmp_path / "RELEASE"
    release.write_text("a" * 40 + "\n")
    monkeypatch.setattr("services.picture.server.RELEASE", release)
    monkeypatch.setenv("SAY_UNCHEESE_MODEL_PROXY_PORT", "18192")
    settings = LiveSettings.from_env()
    release.write_text("b" * 40)
    env = LiveEnvironment("room", stack.path, settings)
    try:
        env.boot()
        assert stack.listen.call_count == 2
        host, port, proxy, _, handler = stack.listen.call_args.args
        assert (host, port) == ("127.0.0.1", 18192)
        assert handler.__module__ == "services.model_proxy.proxy"
        assert isinstance(proxy, ModelProxy)
        assert proxy.record == stack.path.parent / "model-requests.jsonl"
        assert proxy.build_id == "a" * 40
        assert proxy.auth_env is None
        assert (proxy.host, proxy.port, proxy.prefix) == ("127.0.0.1", 11434, "")
        assert proxy.picture_digests() == {DIGEST}
        other = sha256(b"another picture").hexdigest()
        with closing(Ledger(stack.path)) as ledger:
            ledger.grant(other)
        assert proxy.picture_digests() == {DIGEST, other}
        assert env.proxy_thread.daemon and env.proxy_thread.is_alive()
    finally:
        env.teardown()
    assert not env.proxy_thread.is_alive()
    stack.proxy_server.shutdown.assert_called_once()
    stack.proxy_server.server_close.assert_called_once()


def test_proxy_rows_follow_warm_and_failed_card_attempts(stack, monkeypatch):
    from tests.model_proxy.test_proxy import request as send

    env = stack.env
    env.proxy.connect = Mock(side_effect=AssertionError("refusal reached upstream"))
    turn = HelperProfile.agent_turn

    def refused(profile, session, message, timeout):
        path = "/api/show" if "uname" in message else "/api/chat"
        status, _, _ = send(
            env.proxy,
            json.dumps({"prompt": DIGEST}).encode(),
            PATH_INFO=path,
            HTTP_X_WORKSHOP_HELPER=profile.name,
        )
        assert status == 400
        if path == "/api/chat":
            raise TimeoutError
        return turn(profile, session, message, timeout)

    monkeypatch.setattr(HelperProfile, "agent_turn", refused)
    try:
        env.boot()
        result = env.make_card(queue(stack), lambda _: Decision(False, "test"))
        assert result.error
        (warm,) = (env.root / "attempts").glob("*-helper-1")
        rows = []
        for folder in (warm, Path(result.attempt)):
            data = (folder / "model-requests.jsonl").read_text()
            assert DIGEST not in data and "prompt" not in data
            rows.append(json.loads(data))
        assert [row["path"] for row in rows] == ["/api/show", "/api/chat"]
        assert all(row["verdict"] == "picture_digest" for row in rows)
        assert rows == list(map(json.loads, env.proxy.record.read_text().splitlines()))
    finally:
        env.teardown()


def test_untagged_request_during_overlap_stays_in_workshop(stack, tmp_path):
    from tests.model_proxy.test_proxy import request as send

    proxy = stack.env.proxy
    first, second = tmp_path / "one.jsonl", tmp_path / "two.jsonl"
    with proxy.record_attempt("helper-1", first), proxy.record_attempt("helper-2", second):
        status, _, reply = send(proxy, b'{"images":["blocked"]}')
    assert status == 400
    row = json.loads(proxy.record.read_text())
    assert row["verdict"] == json.loads(reply)["rule"]
    assert not first.exists() and not second.exists()


def test_proxy_records_only_the_named_helper_during_overlap(stack, tmp_path):
    from tests.model_proxy.test_proxy import request as send

    proxy = stack.env.proxy
    first, second = tmp_path / "one.jsonl", tmp_path / "two.jsonl"
    with proxy.record_attempt("helper-1", first), proxy.record_attempt("helper-2", second):
        for helper in ("helper-1", "helper-2", "../unknown"):
            status, _, _ = send(
                proxy,
                b'{"images":["blocked"]}',
                PATH_INFO="/api/chat",
                HTTP_X_WORKSHOP_HELPER=helper,
            )
            assert status == 400
    a, b, _ = map(json.loads, proxy.record.read_text().splitlines())
    assert json.loads(first.read_text()) == a
    assert json.loads(second.read_text()) == b


@pytest.mark.parametrize(
    "route, paths",
    [
        ("requesty", [("GET", "/models"), ("POST", "/chat/completions")]),
        ("ollama", [("GET", "/api/tags"), ("POST", "/api/show"), ("POST", "/api/chat")]),
    ],
)
def test_turn_through_written_profile(stack, tmp_path, monkeypatch, route, paths):
    from functools import partial

    from services.workshop import live
    from tests.model_proxy.test_proxy import request as send

    marker = secrets.token_hex()
    monkeypatch.setenv("REQUESTY_API_KEY", marker)
    monkeypatch.setenv("SAY_UNCHEESE_MODEL_ROUTE", route)
    monkeypatch.setenv("SAY_UNCHEESE_MODEL_PROXY_PORT", "18342")
    worker = LiveEnvironment("room", stack.path, LiveSettings.from_env())
    extensions = tmp_path / "extensions"
    (extensions / "openshell").mkdir(parents=True)
    cli = tmp_path / "fake-cli"
    cli.touch()
    for method in ("build", "agent_turn"):
        monkeypatch.setattr(HelperProfile, method, stack.profile_methods[method])
    monkeypatch.setattr(
        live, "HelperProfile", partial(HelperProfile, extensions=extensions, openclaw=cli)
    )
    upstream = Mock()
    response = upstream.return_value.getresponse.return_value
    response.status, response.reason = 200, "OK"
    response.getheaders.return_value = []
    response.read1.return_value = b""
    run = subprocess.run

    def turn(args, *, env, **kwargs):
        if args[0] != str(cli):
            return run(args, env=env, **kwargs)
        if "REQUESTY_API_KEY" in env or marker in env.values():
            pytest.fail("A host setting reached the child")
        profile = worker.profiles[HELPER]
        cfg = json.loads((profile.dir / "openclaw.json").read_text())
        provider = cfg["models"]["providers"][route]
        assert provider["baseUrl"] == "http://127.0.0.1:18342"
        host, port, app, *_ = stack.listen.call_args.args
        assert provider["baseUrl"] == f"http://{host}:{port}"
        app.connect = upstream
        headers = {}
        if route == "requesty":
            assert provider["apiKey"] == "host-model-proxy"
            headers["HTTP_AUTHORIZATION"] = "Bearer " + provider["apiKey"]
        for method, path in paths:
            # A discovery request may lack the provider's custom headers.
            body = b""
            if method == "POST":
                headers["HTTP_X_WORKSHOP_HELPER"] = provider["headers"]["X-Workshop-Helper"]
                # OpenClaw names the model by its id in the written profile.
                (model,) = provider["models"]
                message = {"role": "user", "content": "fixture text"}
                body = json.dumps({"model": model["id"], "messages": [message]}).encode()
            status, _, _ = send(app, body, REQUEST_METHOD=method, PATH_INFO=path, **headers)
            assert status == 200
            call = upstream.return_value.request.call_args
            target = "/v1" + path if route == "requesty" else path
            assert call.args == (method, target) and call.kwargs["body"] == body
            sent = call.kwargs["headers"]
            assert "X-Workshop-Helper" not in sent
            if route == "requesty":
                if sent.get("Authorization") != "Bearer " + marker:
                    pytest.fail("Wrong upstream credential")
                if provider["apiKey"] in str(sent):
                    pytest.fail("Proxy literal reached upstream")
            print(method, path, "->", target)
        stack.boxes[args[args.index("--session-key") + 1]] = ["box-" + HELPER]
        return subprocess.CompletedProcess(args, 0, "{}", "")

    monkeypatch.setattr(subprocess, "run", turn)
    monkeypatch.setattr(openclaw_profile, "_run_turn", turn)
    try:
        assert worker.boot() == [HELPER]
        assert upstream.call_count == len(paths)
        expected = ("router.requesty.ai", None) if route == "requesty" else ("127.0.0.1", 11434)
        assert upstream.call_args.args == expected
        (attempt,) = (worker.root / "attempts").glob("*-helper-1")
        data = (attempt / "model-requests.jsonl").read_text()
        workshop = worker.proxy.record.read_text()
        for log in (workshop, data):
            if marker in log or "fixture text" in log or "host-model-proxy" in log:
                pytest.fail("Request content in verdict log")
        rows = list(map(json.loads, workshop.splitlines()))
        assert [(r["method"], r["path"]) for r in rows] == paths
        assert all(r["verdict"] == "pass" for r in rows)
        tagged = [r for r in rows if r["method"] == "POST"]
        assert list(map(json.loads, data.splitlines())) == tagged
        path = paths[-1][1]
        body = json.dumps({"content": DIGEST}).encode()
        status, _, reply = send(worker.proxy, body, PATH_INFO=path)
        assert status == 400 and json.loads(reply)["rule"] == "picture_digest"
        worker.path = tmp_path / "missing.db"
        status, _, reply = send(worker.proxy, b"{}", PATH_INFO=path)
        assert status == 503 and json.loads(reply)["rule"] == "digests_unavailable"
        assert not worker.path.exists()
        worker.path = stack.path
        assert upstream.call_count == len(paths)
        assert (attempt / "model-requests.jsonl").read_text() == data
    finally:
        worker.teardown()


@pytest.mark.parametrize(
    "route,value,expected",
    [
        (
            "requesty",
            None,
            (
                "nebius/nvidia/nemotron-3-ultra-550b-a55b",
                "deepinfra/nvidia/NVIDIA-Nemotron-3-Super-120B-A12B",
                "fireworks/nemotron-lightning-3.5-30b-a3b",
            ),
        ),
        ("requesty", "", ()),
        ("requesty", "one,two", ("one", "two")),
        ("requesty", "a,b,c,d," + "x" * 200, ("a", "b", "c", "d", "x" * 200)),
        ("ollama", "invalid list", ()),
    ],
)
def test_hosted_fallback_settings(stack, monkeypatch, route, value, expected):
    monkeypatch.setenv("SAY_UNCHEESE_MODEL_ROUTE", route)
    monkeypatch.setenv("REQUESTY_API_KEY", secrets.token_hex())
    field = "SAY_UNCHEESE_HOSTED_FALLBACKS"
    if value is None:
        monkeypatch.delenv(field, raising=False)
    else:
        monkeypatch.setenv(field, value)
    settings = LiveSettings.from_env()
    monkeypatch.setenv(field, "changed")
    proxy = LiveEnvironment("room", stack.path, settings).proxy
    assert proxy.primary_model == settings.model_route.model
    assert proxy.fallbacks == expected


@pytest.mark.parametrize(
    "value",
    ["a, b", "a\tb", "a\nb", "a\x01", "a\x7f", "a\x85", "a,,b", "a,", "x" * 201, "a,b,c,d,e,f"],
)
def test_hosted_fallback_rejects_bad_id(stack, monkeypatch, value):
    monkeypatch.setenv("SAY_UNCHEESE_MODEL_ROUTE", "requesty")
    monkeypatch.setenv("REQUESTY_API_KEY", secrets.token_hex())
    monkeypatch.setenv("SAY_UNCHEESE_HOSTED_FALLBACKS", value)
    with pytest.raises(ValueError, match="SAY_UNCHEESE_HOSTED_FALLBACKS"):
        LiveSettings.from_env()


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("SAY_UNCHEESE_HOSTED_MODEL", "nvidia/nemotron-3-ultra-550b-a55b", "trial terms"),
        ("SAY_UNCHEESE_HOSTED_MODEL", "NVIDIA/nemotron-3-ultra-550b-a55b", "trial terms"),
        # A space or tab must not hide the provider.
        ("SAY_UNCHEESE_HOSTED_MODEL", " nvidia/nemotron-3-ultra-550b-a55b", "without spaces"),
        ("SAY_UNCHEESE_HOSTED_MODEL", "\tnvidia/nemotron-3-ultra-550b-a55b", "without spaces"),
        ("SAY_UNCHEESE_HOSTED_MODEL", "x" * 201, "without spaces"),
        (
            "SAY_UNCHEESE_HOSTED_FALLBACKS",
            "fireworks/a,nvidia/nemotron-3.5-lightning-30b-a3b",
            "trial terms",
        ),
    ],
)
def test_hosted_route_refuses_nvidia_trial_ids(stack, monkeypatch, field, value, message):
    # NVIDIA's own API runs under trial terms that forbid production use.
    monkeypatch.setenv("SAY_UNCHEESE_MODEL_ROUTE", "requesty")
    monkeypatch.setenv("REQUESTY_API_KEY", secrets.token_hex())
    monkeypatch.setenv(field, value)
    with pytest.raises(ValueError, match=message):
        LiveSettings.from_env()


@pytest.mark.parametrize("last", [402, 200, ConnectionRefusedError])
def test_warm_journal_uses_last_request_only(stack, monkeypatch, last):
    from services.workshop.service import _failure
    from tests.model_proxy.test_proxy import chat, replies

    monkeypatch.setenv("SAY_UNCHEESE_MODEL_ROUTE", "requesty")
    monkeypatch.setenv("SAY_UNCHEESE_HOSTED_MODEL", "first")
    monkeypatch.setenv("SAY_UNCHEESE_HOSTED_FALLBACKS", "second")
    monkeypatch.setenv("REQUESTY_API_KEY", secrets.token_hex())
    env = LiveEnvironment("room", stack.path, LiveSettings.from_env())
    env.proxy.connect = Mock()
    env.proxy.connect.return_value.getresponse.return_value.getheaders.return_value = []
    results = [200, 400, last]
    if last is ConnectionRefusedError:
        results.append(last)
    replies(env.proxy.connect, *results)
    pause = Mock()
    monkeypatch.setattr("services.model_proxy.proxy.time.sleep", pause)

    def turn(profile, *args):
        for _ in range(2):
            chat(env.proxy, HTTP_X_WORKSHOP_HELPER=profile.name)
        raise ProfileError("private upstream detail")

    monkeypatch.setattr(HelperProfile, "agent_turn", turn)
    with pytest.raises(ProfileError) as error:
        env.boot()
    expected = "ProfileError at warm helper-1"
    if last != 200:
        expected += " model host refused"
    assert _failure(error.value) == expected
    first, second = map(json.loads, env.proxy.record.read_text().splitlines())
    assert first["tries"] == [{"model": "first", "status": 200}]
    assert second["tries"][1]["model"] == "second"
    if last is ConnectionRefusedError:
        # Every thread shares this clock. Count only the proxy's own pause.
        assert [c.args for c in pause.call_args_list].count((2,)) == 1


@pytest.mark.parametrize("proof", ["fresh", "old", "skew", "missing", "ambiguous", "lagging"])
def test_quarantine_repush_needs_new_load_and_denial(stack, tmp_path, monkeypatch, proof):
    env = stack.env
    helpers = env.boot()
    try:
        assert env.make_card(queue(stack), lambda _: Decision(True, "test-fixture:yes")).card_bytes
        first_deny = LOAD_MS + (15 if proof == "skew" else 1)
        (tmp_path / "denied").write_text(at(DENY, first_deny))
        grants = live_module._grants
        late = True

        def restore_once(policy, rules):
            nonlocal late
            if not late:
                return grants(policy, rules)
            late = False
            load = at(LOAD, LOAD_MS + 10)
            if proof == "missing":
                load = ""
            elif proof == "ambiguous":
                load += "\n" + at(LOAD, LOAD_MS + 11)
            elif proof == "lagging":
                # The old load is absent at refresh, then reappears by itself.
                (tmp_path / "logs").write_text(INITIAL + "\n")
                load = LOAD
            (tmp_path / "load").write_text(load)
            denial = "" if proof in ("old", "skew") else at(DENY, LOAD_MS + 12)
            (tmp_path / "denied").write_text(denial)
            return ["picture"]

        monkeypatch.setattr(live_module, "_grants", restore_once)
        outcome = env.take_back(DIGEST, ASSET, helpers)
        names = [r["event"] for r in outcome.events]
        latest = outcome.events[names.index("quarantine.repushed") + 1 :]
        assert "fetch.denied" in names[: names.index("quarantine.repushed")]
        assert check_order(outcome.events, helpers) == []
        if proof == "fresh":
            assert outcome.status == "complete"
            assert not stack.app._path(ASSET).exists()
            for name in ("download.none_open", "fetch.denied"):
                (fact,) = [r["evidence"] for r in latest if r["event"] == name]
                assert fact["load"]["time_ms"] == LOAD_MS + 10
        else:
            assert outcome.status == "incomplete"
            assert stack.app._path(ASSET).exists()
            assert not {"fetch.denied", "download.cut"} & {r["event"] for r in latest}
            if proof == "skew":
                # Even a new attempt must not reuse the earlier denial.
                (tmp_path / "load").write_text(at(LOAD, LOAD_MS + 13))
                retry = env.take_back(DIGEST, ASSET, helpers)
                assert retry.status == "incomplete"
                assert stack.app._path(ASSET).exists()
            if proof == "old":
                (tmp_path / "load").write_text(at(LOAD, LOAD_MS + 20))
                (tmp_path / "denied").write_text(at(DENY, LOAD_MS + 21))
                retry = env.take_back(DIGEST, ASSET, helpers)
                assert retry.status == "complete"
                assert not stack.app._path(ASSET).exists()
    finally:
        env.teardown()


@pytest.mark.parametrize("failures", [(), (1,), (1, 3), (1, 2, 3), ("box",), ("node",)])
def test_parallel_boot_keeps_order_and_reports_the_first_failure(stack, monkeypatch, failures):
    from dataclasses import replace
    from threading import Barrier, get_ident

    env = LiveEnvironment("room", stack.path, replace(stack.settings, helper_count=3))
    together = Barrier(3, timeout=1)
    done = [Event() for _ in range(4)]
    done[3].set()
    finished = []
    builds = {}
    connections = {}

    def build(profile):
        builds[profile.name] = get_ident()

    def warm(runner, session, attempt):
        helper = runner.profile.name
        number = int(helper[-1])
        assert builds[helper] == get_ident()
        assert session == f"agent:main:{helper}"
        assert attempt.path.name.endswith(helper)
        connections[helper] = runner.ledger.db
        assert runner.ledger.revision > 0
        together.wait()
        assert done[number].wait(1)
        finished.append(number)
        done[number - 1].set()
        if number in failures:
            raise OSError(helper)
        box = 1 if "box" in failures and number == 2 else number
        node = 1 if "node" in failures and number == 2 else number
        return f"box-{box}", f"node-{node}", {"helper": helper}

    monkeypatch.setattr(HelperProfile, "build", build)
    monkeypatch.setattr(live_module.HelperRunner, "warm", warm)
    expected = [f"helper-{i}" for i in (1, 2, 3) if i not in failures]
    if "box" in failures or "node" in failures:
        expected.remove("helper-2")
    try:
        if failures:
            with pytest.raises(PartialBoot if expected else OSError) as caught:
                env.boot()
            if expected:
                assert caught.value.helpers == expected
                error = caught.value.__cause__
            else:
                assert env.gateway.state is None
                error = caught.value
            if 1 in failures:
                assert str(error) in [f"helper-{i}" for i in failures]
                assert error.boot_step == f"warm {error}"
            else:
                assert isinstance(error, GatewayError)
                assert error.boot_step == "warm helper-2"
        else:
            assert env.boot() == expected
        assert finished == [3, 2, 1]
        assert len(set(connections.values())) == len(set(builds.values())) == 3
        assert list(env.bindings) == list(env.warm_turns) == list(env.versions) == expected
    finally:
        env.teardown()


def test_stop_turns_ends_every_first_turn(stack, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from dataclasses import replace
    from threading import Barrier

    env = LiveEnvironment("", stack.path, replace(stack.settings, helper_count=3))
    running = Barrier(4, timeout=3)
    monkeypatch.setattr(HelperProfile, "build", lambda profile: None)

    def warm(runner, session, attempt):
        # A real turn clears an older request first. Only a later one may end it.
        runner.profile._stop.clear()
        running.wait()
        assert runner.profile._stop.wait(3)
        raise OSError("stopped")

    monkeypatch.setattr(live_module.HelperRunner, "warm", warm)
    env.stop_turns()  # Nothing has started. This must not fail.
    with ThreadPoolExecutor(1) as pool:
        boot = pool.submit(env.boot)
        running.wait()
        assert not boot.done()
        env.stop_turns()
        with pytest.raises(OSError, match="stopped"):
            boot.result(timeout=3)
    assert env.gateway.state is None and not env.healthy()


def test_one_failed_start_ends_the_others(stack, monkeypatch):
    from dataclasses import replace

    env = LiveEnvironment("", stack.path, replace(stack.settings, helper_count=3))
    running, failed = Event(), Event()
    seen = []  # Checked below. boot() keeps an error from a helper's own thread.

    def build(profile):
        if profile.name == "helper-3":
            seen.append(("helper-1 ended", failed.wait(3)))

    def warm(runner, session, attempt):
        helper = runner.profile.name
        if helper == "helper-1":
            runner.profile._stop.clear()
            running.set()
            seen.append(("stopped", runner.profile._stop.wait(3)))
            failed.set()
            raise OSError("stopped")
        seen.append((helper, running.wait(3)))
        raise OSError("no model")

    monkeypatch.setattr(HelperProfile, "build", build)
    monkeypatch.setattr(live_module.HelperRunner, "warm", warm)
    with pytest.raises(OSError, match="no model") as caught:
        env.boot()
    assert caught.value.boot_step == "warm helper-2"
    assert env.gateway.state is None
    # helper-3 was not ready yet when helper-2 failed, so it never starts a turn.
    assert sorted(seen) == [("helper-1 ended", True), ("helper-2", True), ("stopped", True)]


@pytest.mark.parametrize("own", [None, 200, 402])
def test_parallel_boot_refusal_belongs_to_failing_turn(stack, monkeypatch, own):
    from dataclasses import replace
    from threading import Barrier

    env = LiveEnvironment("room", stack.path, replace(stack.settings, helper_count=2))
    together = Barrier(2, timeout=1)

    def warm(runner, session, attempt):
        if session.endswith("1") and own:
            (attempt.path / "model-requests.jsonl").write_text(
                json.dumps({"tries": [{"status": own}]})
            )
        if session.endswith("2"):
            env.proxy.record.write_text(json.dumps({"tries": [{"status": 402}]}))
        together.wait()
        if session.endswith("1"):
            raise OSError()
        return "box", "node", {}

    monkeypatch.setattr(live_module.HelperRunner, "warm", warm)
    try:
        with pytest.raises(PartialBoot) as caught:
            env.boot()
        suffix = " model host refused" if own == 402 else ""
        assert caught.value.__cause__.boot_step == "warm helper-1" + suffix
    finally:
        env.teardown()


def test_ready_boot_is_idempotent_and_rejects_late_scene(stack):
    env = stack.env
    try:
        assert env.boot() == [HELPER]
        assert env.boot() == [HELPER]
        assert stack.listen.call_count == 2
        scene = env.root / "core-scene.yaml"
        live_module.control_policy(
            live_module._POLICY / "helper.base.yaml", env.settings.background_host, scene
        )
        with pytest.raises(ValueError, match=live_module._INVALID_SCENE):
            env.boot()
    finally:
        env.teardown()


def test_ready_health_checks_process_guard_and_all_sandboxes(stack, monkeypatch):
    env = stack.env
    assert not env.healthy()
    try:
        env.boot()
        assert env.healthy()
        with monkeypatch.context() as patch:
            patch.setattr(env.gateway.proc.poll, "return_value", 1)
            assert not env.healthy()
        with monkeypatch.context() as patch:
            patch.setattr(env.gateway, "guard_alive", lambda: False)
            assert not env.healthy()
        with monkeypatch.context() as patch:
            patch.setattr(env, "_listed", Mock(side_effect=[None, [], ["other"], OSError]))
            for _ in range(4):
                assert not env.healthy()
        # A sandbox that stopped or broke is still on the list, and cannot make a card.
        for phase in ("UNSPECIFIED", "ERROR", "STOPPED", "SUSPENDED", "DELETING"):
            stack.phase = getattr(live_module.api, f"SANDBOX_PHASE_{phase}")
            assert not env.healthy()
            assert env._listed() == ["box-helper-1"]
    finally:
        env.teardown()


@pytest.mark.parametrize("picture", [False, True])
def test_ready_proxy_exception_ends_at_adoption(stack, picture):
    from dataclasses import replace

    from tests.model_proxy.test_proxy import request as send

    path = stack.path if picture else stack.path.with_name("empty.db")
    Ledger(path).close()
    settings = replace(stack.settings, config=replace(stack.settings.config, ready_room=True))
    env = LiveEnvironment("", path, settings)
    env.proxy.connect = Mock(side_effect=AssertionError("Unexpected forwarding"))
    if picture:
        assert env._picture_digests() == {DIGEST}
        send(env.proxy, json.dumps({"text": DIGEST}).encode())
        assert json.loads(env.proxy.record.read_text())["verdict"] == "picture_digest"
    else:
        assert env._picture_digests() == set()
    env.adopt("visitor")
    assert env.workshop_id == "visitor"
    if not picture:
        assert send(env.proxy, b"{}")[0] == 503
        assert json.loads(env.proxy.record.read_text())["verdict"] == "digests_unavailable"
        with pytest.raises(ValueError):
            LiveEnvironment("ordinary", path, stack.settings)._picture_digests()
    env.proxy.connect.assert_not_called()


def test_owner_chat_uses_ollama_compatibility_path(stack):
    path = stack.path.with_name("owner.db")
    Ledger(path).close()
    env = LiveEnvironment("owner", path, stack.settings)
    env.proxy.connect = Mock()
    conn = env.proxy.connect.return_value
    conn.getresponse.side_effect = OSError("private")
    assert env.owner_model_check()["passed"] is False
    assert conn.request.call_args.args == ("POST", "/v1/chat/completions")
    assert json.loads(env.proxy.record.read_text())["verdict"] == "upstream_error"
    with pytest.raises(ValueError, match="Missing or invalid"):
        env._picture_digests()


def test_ready_proxy_requires_feature_and_no_visitor(stack):
    path = stack.path.with_name("empty.db")
    Ledger(path).close()
    with pytest.raises(ValueError, match="Missing or invalid"):
        LiveEnvironment("", path, stack.settings)._picture_digests()


def test_a_take_back_tells_every_plugin_the_path_and_the_bare_id(caplog):
    admin = Mock()
    told, broken = Mock(), Mock()
    broken.withdraw.side_effect = OSError
    picture = live_module._ToldPicture(admin, {"h1": broken, "h2": told}, lambda: 7)
    picture.takeback("abc123")
    admin.takeback.assert_called_once_with("abc123")
    told.withdraw.assert_called_once_with(7, ["/p/abc123", "abc123"])
    # One plugin that cannot be told never stops the others or the take-back.
    assert "h1, OSError" in caplog.text and "abc123" not in caplog.text


@pytest.mark.parametrize("gateway", ["running", "ended"])
def test_a_tool_record_that_cannot_be_copied_keeps_its_folder_for_the_next_cleanup(
    stack, monkeypatch, gateway
):
    env = stack.env
    env.boot()
    gw = env.gateway
    gw.stop = Mock(wraps=gw.stop)
    source = env.profiles[HELPER].dir / "tool-calls.jsonl"
    source.write_text('{"first": 1}\n')
    kept = env.root / "tool-calls" / f"{HELPER}.jsonl"
    if gateway == "ended":
        gw.proc.kill()
        gw.proc.wait()
    with monkeypatch.context() as patch:
        patch.setattr(env, "_keep_tool_record", Mock(side_effect=OSError))
        with pytest.raises(GatewayError, match=f"tool record {HELPER}"):
            env.teardown()
    # The sandbox is gone, but the gateway that would delete the folder is still there.
    gw.stop.assert_not_called()
    assert source.exists() and not kept.exists() and HELPER in env.unkept_records
    env.teardown()
    assert kept.read_text() == '{"first": 1}\n'
    assert not env.unkept_records and not env.profiles and gw.state is None
    gw.stop.assert_called_once()


def test_a_failed_second_copy_never_spoils_the_first(stack, monkeypatch):
    env = stack.env
    env.boot()
    profile = env.profiles[HELPER]
    (profile.dir / "tool-calls.jsonl").write_text('{"first": 1}\n')
    env._keep_tool_record(HELPER, profile)
    kept = env.root / "tool-calls" / f"{HELPER}.jsonl"
    (profile.dir / "tool-calls.jsonl").write_text('{"first": 1}\n{"second": 2}\n')
    with monkeypatch.context() as patch:
        patch.setattr(live_module.os, "fdopen", Mock(side_effect=OSError))
        with pytest.raises(OSError):
            env._keep_tool_record(HELPER, profile)
    assert kept.read_text() == '{"first": 1}\n'
    assert sorted(path.name for path in kept.parent.iterdir()) == [kept.name]
    env.teardown()
