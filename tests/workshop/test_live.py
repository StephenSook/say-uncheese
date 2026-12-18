"""Exercise the workshop boundary without starting any external services."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from threading import Barrier

import pytest

from services.broker.helpers import JOB, Decision
from services.ledger import Ledger
from services.workshop.environment import CardRequest
from tests.broker.test_helpers import FakeIntake, FakeProfile, job, reply, runner
from tests.workshop import live_doubles as doubles


class NoLedger:
    def __getattr__(self, name):
        raise AssertionError(f"Unexpected ledger use: {name}")


@pytest.mark.parametrize(
    "store,error",
    [
        ({}, None),
        ({"photo": None}, "the card was made without the picture"),
        ({"photo": "ab" * 32}, "the card holds a different picture than this job's"),
        ({"digest": "cd" * 32}, "intake card bytes do not match the intake digest"),
    ],
)
def test_service_owns_version_and_render(tmp_path, store, error):
    intake = FakeIntake(tmp_path)

    def turn():
        intake.store(**store)
        return reply("CARD_READY")

    helper = runner(tmp_path, NoLedger(), FakeProfile(turn), intake)
    default = helper.decide
    result = helper.make_card(
        job(), version=17, render=False, decide=lambda draft: Decision(False, "test-fixture:no")
    )
    assert result.ledger_version == 17 and not result.ledger_digest_matches
    assert result.card_bytes == (None if error else b"card png")
    assert result.errors == ([error] if error else [])
    assert not result.approved and helper.decide is default
    assert "card png" not in repr(result)
    summary = json.loads((Path(result.attempt) / "summary.json").read_bytes())
    assert summary["ledger_version"] == 17 and "card_bytes" not in summary


@pytest.fixture
def room(monkeypatch, tmp_path):
    from services.workshop import live

    monkeypatch.setattr(live, "Gateway", doubles.Gateway)
    monkeypatch.setattr(live, "HelperProfile", doubles.Profile)
    monkeypatch.setattr(live, "Approver", doubles.Approver)
    env = live.LiveEnvironment(
        "One_room",
        tmp_path / "ledger.db",
        doubles.settings(tmp_path),
        doubles.Intake(tmp_path),
        facts_for=lambda env: facts,
    )
    facts = object()
    env.expected_facts = facts
    return env


def request_for(helper, version=1):
    return CardRequest(version, helper, "foil-v1", doubles.ORIGIN, doubles.PHOTO)


def test_boot_and_parallel_jobs(room):
    assert room.boot() == doubles.HELPERS
    root = room.settings.config.evidence_root / "One_room"
    assert room.gateway.evidence == root / "gateway"
    assert room.gateway.guard_ledger == room.ledger_path
    assert room.profile.built and room.profile.model == room.settings.model
    assert room.profile.image == room.settings.image
    assert room.approver.options == dict(
        sandbox_workspace="default",
        picture_host=doubles.HOST,
        picture_port=443,
        worker_binary=doubles.WORKER,
        prover=room.gateway.prefix / "bin/openshell-prover",
        boundary_base=Path("policy/boundary/no-photo.yaml").resolve(),
    )
    barrier = Barrier(2)

    def make(helper):
        seen = []

        def decide(request):
            barrier.wait(timeout=3)
            seen.append(request)
            return Decision(len(seen) == 2, "test-fixture:" + helper)

        outcome = room.make_card(request_for(helper), decide)
        assert outcome.card_bytes == helper.encode() and outcome.fetched and not outcome.error
        attempt = Path(outcome.attempt)
        assert attempt.parent == root / "attempts"
        card = json.loads((attempt / "job.json").read_bytes())
        assert JOB.fullmatch(card.pop("job_id"))
        assert card == dict(
            helper_id=helper,
            session_key=f"agent:main:{helper}",
            asset_id=doubles.ORIGIN,
            asset_sha256=doubles.PHOTO,
            recipe_id="foil-v1",
            picture_path=f"/p/{doubles.ORIGIN}",
        )
        first, second = seen
        assert first.request_id != second.request_id
        for draft in seen:
            assert draft.public() == dict(
                request=draft.request_id,
                helper=helper,
                method="GET",
                host=doubles.HOST,
                path=card["picture_path"],
                binary=doubles.WORKER,
            )
        assert room.approver.calls[f"box-{helper}"] == ("second", second.shown_sha256, second.path)
        assert second.shown_sha256 == sha256(b"second").hexdigest()
        return second.request_id

    with ThreadPoolExecutor(2) as pool:
        assert len(set(pool.map(make, doubles.HELPERS[:2]))) == 2
    assert len(room.intake.jobs) == 2


def test_wrong_picture_and_plain_card(room, monkeypatch):
    room.boot()
    room.intake.photo = "ae" * 32
    result = room.make_card(request_for("helper-1"), lambda _: Decision(True, "test-fixture:yes"))
    assert not result.fetched and result.card_bytes is None
    assert result.error == "the card holds a different picture than this job's"
    monkeypatch.setattr("services.renderer_py.render.render", doubles.render)
    assert room.render_plain("tag-v1") == b"tag-v1"


@pytest.mark.parametrize("step", ["start", "profile", "build", "approver", "runner"])
def test_boot_failure(room, monkeypatch, step):
    from services.workshop import live

    def fail(*args, **kwargs):
        raise RuntimeError("private detail")

    target, name = {
        "start": (doubles.Gateway, "start"),
        "profile": (live, "HelperProfile"),
        "build": (doubles.Profile, "build"),
        "approver": (live, "Approver"),
        "runner": (live, "HelperRunner"),
    }[step]
    monkeypatch.setattr(target, name, fail)
    with pytest.raises(EnvironmentError, match="workshop"):
        room.boot()
    assert len(room.gateway.stops) == 1
    room.teardown()
    assert len(room.gateway.stops) == 1


def test_teardown_twice(room):
    room.boot()
    room.gateway.sandboxes.append("box-helper-1")
    first = room.teardown()
    assert first == room.teardown()
    assert first == dict(state_removed=True, errors=[], leftover_containers=["left"])
    assert room.gateway.stops == [[f"box-{h}" for h in doubles.HELPERS]]
    assert json.loads((room.gateway.evidence / "teardown.json").read_bytes()) == first


def test_take_back_binds_every_session(room, monkeypatch):
    from services.broker.settle import Settle
    from services.workshop import live

    room.boot()
    with closing(Ledger(room.ledger_path)) as ledger:
        ledger.grant(doubles.PHOTO)
    calls = []

    def capture(**options):
        calls.append(doubles.TakeBack(**options))
        return calls[-1]

    monkeypatch.setattr(live, "TakeBack", capture)
    outcome = room.take_back(doubles.PHOTO, doubles.ORIGIN, doubles.HELPERS)
    [broker] = calls
    args = broker.options
    assert args["workshop_id"] == "One_room"
    assert args["picture"] is room.settings.admin
    assert args["facts"] is room.expected_facts
    assert args["guard_alive"] == room.gateway.guard_alive
    assert args["policies"].gateway is room.gateway
    assert isinstance(args["quarantine"], Settle)
    assert args["evidence"] == room.gateway.evidence.parent / "takeback"
    asset, origin, rule, helpers = broker.args
    assert (asset, origin) == (doubles.PHOTO, doubles.ORIGIN)
    assert rule == dict(
        host=doubles.HOST, port=443, method="GET", path=f"/p/{origin}", binary=doubles.WORKER
    )
    assert [(h.helper_id, h.sandbox) for h in helpers] == [(h, f"box-{h}") for h in doubles.HELPERS]
    assert all(h.replacement_policy == room.profile.base_policy for h in helpers)
    with closing(Ledger(room.ledger_path)) as ledger:
        assert outcome.revision == ledger.revision
    assert outcome.status == "incomplete" and outcome.events == [{"event": "receipt.ready"}]


@pytest.mark.parametrize("check", ["pass", "lost", "error", "wrong-bytes"])
def test_release_requires_recorded_check(room, monkeypatch, check):
    asset = doubles.PHOTO
    with closing(Ledger(room.ledger_path)) as ledger:
        rev = ledger.grant(asset)
        old = ledger.queue("foil-v1", [asset], rev)
        withdrawal = ledger.take_back(asset)
    if check == "lost":
        monkeypatch.setattr(Ledger, "record_release_check", lambda *args: None)
    if check == "error":
        monkeypatch.setattr("services.renderer_py.render.render", doubles.render)
    if check == "wrong-bytes":
        send = Ledger.send

        def wrong(*args):
            send(*args)
            return b"changed"

        monkeypatch.setattr(Ledger, "send", wrong)
    [outcome] = room.rebuild(asset, withdrawal.revision)
    assert outcome.version == withdrawal.replacements[0] and outcome.replaces == old
    with closing(Ledger(room.ledger_path)) as ledger:
        [row] = ledger.accounting(asset, withdrawal.revision)["rows"]
        if check == "pass":
            assert row["status"] == "passed" and row["release_check"] is True
            assert sha256(outcome.card_bytes).hexdigest() == ledger.version_digest(outcome.version)
            assert outcome.reason is None
        else:
            assert outcome.card_bytes is None and outcome.reason in (
                "failed",
                "pending",
                "unverified",
            )


def test_factory_requires_facts_and_separates_workshops(room, tmp_path):
    from services.workshop.live import live_factory

    with pytest.raises(TypeError, match="facts_for"):
        live_factory(room.settings, intake=room.intake)
    with pytest.raises(TypeError, match="facts_for"):
        live_factory(room.settings, intake=room.intake, facts_for=None)

    seen = []

    def facts_for(env):
        seen.append(env.workshop_id)
        return room.expected_facts

    factory = live_factory(room.settings, intake=room.intake, facts_for=facts_for)
    one = factory("one", tmp_path / "first")
    two = factory("two", tmp_path / "second")
    one.boot()
    two.boot()
    assert one.gateway.name != two.gateway.name and one.gateway.port != two.gateway.port
    assert one.intake is two.intake is room.intake
    assert one.facts_for(one) is two.facts_for(two) is room.expected_facts
    assert seen == ["one", "two"]
    one.teardown()
    one.teardown()
    three = factory("three", tmp_path / "third")
    three.boot()
    assert three.gateway.port == one.gateway.port
    two.teardown()
    three.teardown()


@pytest.fixture
def configured(monkeypatch, tmp_path):
    import secrets

    path = tmp_path / "admin"
    path.write_text(secrets.token_urlsafe(32) + "\n")
    for key, value in dict(
        ORIGIN_ROOT=tmp_path / "origin",
        EVIDENCE_ROOT=tmp_path / "evidence",
        PICTURE_HOST=doubles.HOST,
        IMAGE="sandbox:local",
        PICTURE_ADMIN="http://127.0.0.1:8090",
        PICTURE_ADMIN_TOKEN_FILE=path,
    ).items():
        monkeypatch.setenv("SAY_UNCHEESE_" + key, str(value))
    for field in ("INTAKE_HOST", "API_HOST", "API_PORT", "INTAKE_PORT", "MODEL", "PAGE_ORIGIN"):
        monkeypatch.delenv("SAY_UNCHEESE_" + field, raising=False)
    return path


def test_settings(configured, monkeypatch):
    from services.workshop.config import LiveSettings

    settings = LiveSettings.from_env()
    assert settings.model == doubles.ollama_route()
    assert settings.image == "sandbox:local"
    assert settings.admin.base_url == "http://127.0.0.1:8090"
    if settings.admin.token != configured.read_text().strip() or settings.admin.token in repr(
        settings
    ):
        pytest.fail("Admin file did not stay private")
    assert (settings.intake_host, settings.intake_port) == ("127.0.0.1", 8091)
    monkeypatch.setenv("SAY_UNCHEESE_MODEL", "local:small")
    assert LiveSettings.from_env().model == doubles.ollama_route("local:small")


@pytest.mark.parametrize("problem", ["missing", "short", "newline", "space", "unicode"])
def test_settings_require_token_file(configured, monkeypatch, problem):
    from services.workshop.config import LiveSettings

    monkeypatch.setenv("PICTURE_ADMIN_TOKEN", configured.read_text().strip())
    if problem == "missing":
        configured.unlink()
    else:
        value = {
            "short": "x",
            "newline": "x" * 20 + "\ny",
            "space": " " + "x" * 20,
            "unicode": "ü" * 20,
        }[problem]
        configured.write_text(value)
    with pytest.raises(ValueError, match="PICTURE_ADMIN_TOKEN_FILE"):
        LiveSettings.from_env()


@pytest.mark.parametrize(
    "field,bad",
    [
        ("PICTURE_HOST", "localhost"),
        ("PICTURE_ADMIN", "http://public.example.org"),
        ("PICTURE_ADMIN", "https://bad host"),
        ("PICTURE_ADMIN", "https://a.example:0"),
        ("INTAKE_HOST", "bad host"),
        ("INTAKE_PORT", "65536"),
        ("API_HOST", "host/path"),
        ("PAGE_ORIGIN", "https://page.example/path"),
        ("API_PORT", "-1"),
        ("MODEL", " "),
        ("IMAGE", ""),
        ("IMAGE", "--argument"),
    ],
)
def test_settings_reject_bad_values(configured, monkeypatch, field, bad):
    from services.workshop.config import LiveSettings

    monkeypatch.setenv("SAY_UNCHEESE_" + field, bad)
    with pytest.raises(ValueError):
        LiveSettings.from_env()


def test_admin_base(configured, monkeypatch):
    from services.workshop.config import LiveSettings

    monkeypatch.setenv("SAY_UNCHEESE_PICTURE_ADMIN", "https://-bad.example")
    with pytest.raises(ValueError):
        LiveSettings.from_env()
    monkeypatch.setenv("SAY_UNCHEESE_PICTURE_ADMIN", "http://127.0.0.1:8090/")
    assert LiveSettings.from_env().admin.base_url == "http://127.0.0.1:8090"


def test_entry_point_refuses_missing_facts():
    import subprocess
    import sys

    result = subprocess.run(
        [sys.executable, "-B", "-m", "services.workshop"],
        capture_output=True,
        text=True,
        check=False,
        env={},
        timeout=10,
    )
    assert result.returncode != 0
    assert "live facts" in result.stderr and "Traceback" not in result.stderr


def test_sigterm_drains_workshops_before_intake(configured, monkeypatch):
    import secrets
    import signal
    from threading import Event
    from unittest.mock import MagicMock

    from services.api.session import Sessions
    from services.workshop import __main__ as entry

    events = []
    running = Event()
    stop = Event()
    intake = MagicMock()
    intake.__enter__.return_value = intake
    intake.__exit__.side_effect = lambda *args: events.append("closed")

    def serve_intake():
        running.set()
        assert stop.wait(5)

    def shutdown():
        events.append("shutdown")
        stop.set()

    intake.serve_forever.side_effect = serve_intake
    intake.shutdown.side_effect = shutdown
    server = MagicMock(return_value=intake)
    monkeypatch.setattr(entry, "make_server", server)
    monkeypatch.setattr(entry.Sessions, "from_env", lambda: Sessions(secrets.token_bytes(32)))
    monkeypatch.setattr(entry.Workshops, "close", lambda self: events.append("drain"))
    previous = signal.getsignal(signal.SIGTERM)

    def serve(app, host, port):
        assert (host, port) == ("127.0.0.1", 8080)
        assert running.wait(2)
        assert server.call_args.args[:2] == ("127.0.0.1", 8091)
        env = app.service.factory("room", configured.parent / "ledger.db")
        assert env.intake is server.call_args.args[2]
        signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)

    monkeypatch.setattr(entry.ApiApp, "serve", serve)
    with pytest.raises(SystemExit) as caught:
        entry.serve(entry.LiveSettings.from_env(), facts_for=lambda env: object())
    assert caught.value.code == 0
    assert signal.getsignal(signal.SIGTERM) == previous
    assert events == ["drain", "shutdown", "closed"]


def test_services_do_not_import_tests():
    import ast

    def imports(source):
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                yield from (alias.name for alias in node.names)
            if isinstance(node, ast.ImportFrom):
                yield node.module or ""

    def forbidden(source):
        return any(name.split(".")[0] == "tests" for name in imports(source))

    assert forbidden("import os, tests.workshop") and forbidden("from tests import x")
    files = set(Path("services").rglob("*.py"))
    assert Path("services/workshop/live.py") in files
    assert not [path for path in files if forbidden(path.read_bytes())]


def test_repeat_scripted_warm_does_not_create_another_sandbox(tmp_path):
    from unittest.mock import Mock

    from services.broker.helpers import WARM_MESSAGE
    from tests.live.test_workshop_live import WorkshopProfile

    gateway = Mock()
    gateway.exec.return_value = reply("ok")
    profile = WorkshopProfile(gateway=gateway, model=None, image="local", base_policy=tmp_path)
    profile.build()
    for _ in range(2):
        profile.agent_turn("agent:main:helper-1", WARM_MESSAGE)
    assert len(profile.sandboxes()["agent:main:helper-1"]) == 1
    assert gateway.create_sandbox.call_count == len(doubles.HELPERS)


def test_live_api_driver_offline(room, monkeypatch):
    from types import SimpleNamespace

    from services.workshop import live, service
    from tests.api.test_images import PNG
    from tests.live.test_workshop_live import exercise

    monkeypatch.setattr(service, "secrets", SimpleNamespace(token_urlsafe=lambda n: doubles.ORIGIN))
    monkeypatch.setattr(live, "TakeBack", doubles.TakeBack)
    room.intake.photo = sha256(PNG).hexdigest()
    factory = live.live_factory(room.settings, intake=room.intake, facts_for=room.facts_for)
    with closing(service.Workshops(room.settings.config, factory)) as workshops:
        receipt = exercise(workshops, timeout=15)
        assert receipt["takeback"] == "incomplete"


def test_scripted_facts_read_the_withdrawal_after_commit(room):
    from tests.api.test_images import PNG
    from tests.live.test_workshop_live import WorkshopFacts

    room.boot()
    asset = sha256(PNG).hexdigest()
    with closing(Ledger(room.ledger_path)) as ledger:
        revision = ledger.grant(asset)
        ledger.queue("post-v1", [asset], revision)
        facts = WorkshopFacts(room)
        withdrawal = ledger.take_back(
            asset,
            rule=dict(
                host=doubles.HOST,
                method="GET",
                port=443,
                path=f"/p/{doubles.ORIGIN}",
                binary=doubles.WORKER,
            ),
        )
        assert facts.rebuild(None).status == "rebuilt"
        [replacement] = room.rebuild(asset, withdrawal.revision)
        assert replacement.card_bytes and not replacement.reason
