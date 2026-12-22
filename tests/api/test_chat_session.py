"""Exercise owner chat with real profiles, without running Docker or a model."""

import json
import logging
import os
import secrets
import stat
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import mkdtemp
from unittest.mock import Mock

import pytest

from services.api import remote
from services.api.app import ApiApp
from services.api.routes import API_ROUTES
from services.api.session import Sessions
from services.broker import gateway
from services.broker.openclaw_profile import HelperProfile, ollama_route
from services.worker.server import WorkerServer
from services.workshop import live, service
from services.workshop.config import Config
from services.workshop.service import Workshops
from tests.api import test_owner
from tests.api.test_app import ORIGIN, call, workshop
from tests.api.test_owner import OWNER, events, open_owner, upload
from tests.worker.test_rpc import connect
from tests.workshop.test_ready_room import wait

credential = test_owner.credential


@pytest.fixture
def profiles(tmp_path, monkeypatch):
    monkeypatch.setattr(gateway, "STATE_ROOT", tmp_path)
    extensions = tmp_path / "extensions"
    (extensions / "openshell").mkdir(parents=True)
    binary = tmp_path / "openclaw"
    binary.touch()
    config = Config(tmp_path / "origin", "pictures.example.org", tmp_path / "rooms")
    settings = live.LiveSettings(
        config,
        binary,
        17691,
        Mock(),
        "background.example.org",
        8091,
        8093,
        "test",
        ollama_route(),
        "test-image",
        2,
    )

    def profile(*args, **kwargs):
        return HelperProfile(*args, **kwargs, extensions=extensions, openclaw=binary)

    monkeypatch.setattr(live, "HelperProfile", profile)
    made = []

    def factory(wid, path):
        env = live.LiveEnvironment(wid, path, settings)
        made.append(env)
        env.base.write_text("version: 1\n")
        env.owner_model_check = Mock(return_value=dict(passed=True, model="test", elapsed_ms=0))
        env.owner_ready = Mock(return_value=(True, ""))
        env.healthy = Mock(return_value=True)
        env.teardown = Mock()  # Keep the folders to distinguish unlink from gateway shutdown.
        env._ask_greeting = Mock()
        env._runner = lambda name, *_: Mock(
            evidence_root=env.root / "attempts", warm=lambda *_: (name, "box-" + name, {})
        )

        def boot():
            if env.gateway.state is None:
                env.gateway.state = Path(mkdtemp(prefix="su.", dir=tmp_path))
                (env.gateway.state / "home").mkdir()
            env._warm_helpers()
            return list(env.bindings)

        env.boot = boot
        return env

    yield config, factory
    # teardown is mocked above to keep the folders, so close the reservation handles.
    for env in made:
        handle, env.gateway._state_handle = env.gateway._state_handle, None
        if handle is not None:
            os.close(handle)


def paths(env):
    files = []
    for profile in env.profiles.values():
        config = json.loads((profile.dir / "openclaw.json").read_bytes())
        files.append(Path(config["plugins"]["entries"]["say-uncheese"]["config"]["session_file"]))
    assert len(files) == 2
    return files


@pytest.mark.parametrize("owner", [True, False])
def test_warm_profiles_on_private_socket(profiles, credential, monkeypatch, caplog, capsys, owner):
    config, factory = profiles
    caplog.set_level(logging.DEBUG)
    with (
        closing(Workshops(replace(config, ready_room=True), factory, helper_count=2)) as rooms,
        WorkerServer("rpc", rooms, 42, peer_uid=lambda _: 42, bind_and_activate=False) as server,
    ):
        wait(rooms, lambda: "" in rooms._rooms and rooms._rooms[""].boot_result.done())
        rooms._rooms[""].boot_result.result()
        files = paths(rooms._rooms[""].env)
        assert not any(p.exists() for p in files)
        monkeypatch.setattr(remote, "_connect", lambda _: connect(server))
        app = ApiApp(remote.RemoteWorkshops("rpc"), Sessions(secrets.token_bytes(32)), ORIGIN)
        session = open_owner(app, credential) if owner else workshop(app)
        base, auth = session
        token = auth.removeprefix("Bearer ")
        tokens = {token}
        wid = base.split("/")[-1]
        for path in files:
            if not owner:
                assert not path.exists()
                continue
            info = path.lstat()
            assert stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
            assert info.st_uid == os.getuid() and info.st_nlink == 1
            saved = json.loads(path.read_bytes())
            chat = saved.pop("token")
            if chat == token or saved != dict(api="http://127.0.0.1:8080", workshop_id=wid):
                pytest.fail("Unexpected workshop session.")
            tokens.add(chat)
            assert app.sessions.check("Bearer " + chat, wid, "takeback").kind == "takeback"
            assert app.sessions.check(auth, wid, "owner").kind == "owner"
        log = events(app, session)
    assert not any(p.exists() for p in files)
    output = repr((log, capsys.readouterr(), caplog.text))
    if any(value in output for value in tokens):
        pytest.fail("Workshop token in logs.")


@pytest.mark.parametrize(
    "route",
    [r for r in API_ROUTES if "{id}" in r.path and r.handler != "_take_back"],
    ids=lambda r: r.handler,
)
def test_chat_cannot_use_other_workshop_routes(profiles, credential, route):
    config, factory = profiles
    with closing(Workshops(config, factory, helper_count=2)) as rooms:
        app = ApiApp(rooms, Sessions(secrets.token_bytes(32)), ORIGIN)
        base, _ = open_owner(app, credential)
        wid = base.split("/")[-1]
        state = rooms._room(wid).env.gateway.state
        path = next(state.glob("home/.openclaw-*/session.json"))
        auth = "Bearer " + json.loads(path.read_bytes())["token"]
        call(app, route.method, route.path.format(id=wid, card="c1"), 403, auth=auth)


@pytest.mark.parametrize("end", ["takeback", "expiry", "failure", "retry_unlink"])
def test_cold_owner_lifetime(profiles, credential, end, caplog, monkeypatch):
    config, factory = profiles
    with closing(Workshops(config, factory, helper_count=2)) as rooms:
        app = ApiApp(rooms, Sessions(secrets.token_bytes(32)), ORIGIN)
        base, auth = session = open_owner(app, credential)
        room = rooms._room(base.split("/")[-1])
        env = room.env
        assert env.gateway.state is not None
        files = sorted(env.gateway.state.glob("home/.openclaw-*/session.json"))
        assert len(files) == 2
        if end == "expiry":
            room.remaining = lambda: 0
            rooms._expire()
            wait(rooms, lambda: not rooms._rooms)
        else:
            upload(app, session)
            if end == "failure":
                env.boot = Mock(side_effect=RuntimeError(auth[7:]))
            else:
                env.boot()
                assert sorted(paths(env)) == files and all(p.exists() for p in files)
                env.boot = Mock(return_value=list(env.bindings))
                room.prepare = lambda: None
            call(app, "POST", base + "/grant", auth=auth)
            rooms.wait_for_jobs(room.wid, 2)
            if end in ("takeback", "retry_unlink"):
                assert all(p.exists() for p in files)
                if end == "retry_unlink":
                    unlink = Path.unlink
                    failures = [files[0]]

                    def fail_once(path, **kwargs):
                        if path in failures:
                            failures.remove(path)
                            raise OSError(auth[7:])
                        unlink(path, **kwargs)

                    monkeypatch.setattr(Path, "unlink", fail_once)
                else:
                    auth = "Bearer " + json.loads(files[0].read_bytes())["token"]
                call(app, "POST", base + "/takeback", auth=auth)
                assert not rooms.origin._path(room.origin_id).exists()
                if auth[7:] in caplog.text:
                    pytest.fail("Workshop token in cleanup log.")
            else:
                assert room.state == "failed" and "Workshop run failed" in caplog.text
                if auth[7:] in caplog.text:
                    pytest.fail("Workshop token in failure log.")
        assert not any(p.exists() for p in files)


def test_retire_records_teardown_on_chat_error(profiles, credential, monkeypatch, caplog):
    config, factory = profiles
    with closing(Workshops(config, factory, helper_count=2)) as rooms:
        app = ApiApp(rooms, Sessions(secrets.token_bytes(32)), ORIGIN)
        base, _ = open_owner(app, credential)
        room = rooms._room(base.split("/")[-1])
        assert not room.marker.exists()
        with monkeypatch.context() as patch:
            patch.setattr(service, "remove_sessions", Mock(side_effect=OSError("private detail")))
            room.retire()
        assert room.retired
        assert json.loads(room.marker.read_text())["workshop"] == room.wid
        assert "OSError" in caplog.text and "private detail" not in caplog.text


def test_restart_removes_stale_session_before_first_upload(profiles, caplog):
    config, factory = profiles
    config.evidence_root.mkdir()
    root = Path(mkdtemp(dir=config.evidence_root))
    env = factory(secrets.token_urlsafe(16), root / "ledger.db")
    env.open_chat(secrets.token_urlsafe())
    files = list(env.gateway.state.glob("home/.openclaw-*/session.json"))
    assert len(files) == 2
    files[0].unlink()
    part = files[0].with_name(".session.json.part")
    part.touch()
    unrelated = files[0].with_name(".session-history")
    unrelated.touch()
    bad = root / "chat-su.invalid-private-detail"
    bad.touch()
    old = Path(mkdtemp(dir=config.evidence_root))
    record = old / "teardown.json"
    record.write_text(json.dumps(dict(workshop="old", keep_ledger=False, origin="")))
    with closing(Workshops(config, factory)) as rooms:
        wait(rooms, lambda: not rooms._rooms)
        assert not record.exists()
        assert "ValueError" in caplog.text and bad.name not in caplog.text
        assert not any(p.exists() for p in files)
        assert not part.exists() and unrelated.exists()


def test_partial_write_fails_admission_and_removes_sessions(profiles, credential, monkeypatch):
    config, factory = profiles
    replace = os.replace
    writes = []

    def fail_second(source, target):
        if Path(target).name == "session.json":
            assert Path(source).parent == Path(target).parent
            writes.append(Path(target))
            if len(writes) == 2:
                raise OSError
        replace(source, target)

    monkeypatch.setattr(os, "replace", fail_second)
    with closing(Workshops(config, factory, helper_count=2)) as rooms:
        app = ApiApp(rooms, Sessions(secrets.token_bytes(32)), ORIGIN)
        call(app, "POST", OWNER, 500, auth="Bearer " + credential)
        assert len(writes) == 2 and not any(p.exists() for p in writes)
        assert rooms.status()["workshops_open"] == 0


def test_owner_docs_name_the_private_file():
    photos = Path("docs/API.md").read_text().split("## Owner photos")[1].split("\n## ")[0]
    assert "session.json" in photos and "0600" in photos
    assert "takeback-only token" in photos
