"""Exercise the take-back route with a real workshop and in-process requests."""

import secrets
from contextlib import closing
from threading import Event

import pytest

from services.api.app import ApiApp
from services.api.session import Sessions
from services.workshop.config import Config
from services.workshop.service import Workshops
from tests.api.test_app import ORIGIN, call, workshop
from tests.api.test_images import PNG
from tests.workshop.doubles import RecordingEnvironment
from tests.workshop.test_service import HELPERS, PLAIN, drafts


@pytest.fixture
def api_room(tmp_path):
    config = Config(tmp_path, "picture.example.org", tmp_path / "evidence")
    env = RecordingEnvironment(HELPERS, b"picture-card", PLAIN, [{"event": "takeback.committed"}])
    with closing(Workshops(config, env.factory)) as service:
        yield service, env


def begin(service):
    app = ApiApp(service, Sessions(secrets.token_bytes(32)), ORIGIN)
    base, auth = workshop(app)
    call(app, "POST", base + "/picture", auth=auth, body=PNG, CONTENT_TYPE="image/png")
    call(app, "POST", base + "/grant", auth=auth)
    return app, base, auth


def check_success(app, base, auth, env):
    _, result = call(app, "POST", base + "/takeback", 200, auth=auth)
    [revision] = [args[-1] for args in env.calls if args[0] == "rebuild"]
    assert result == {"status": "complete", "revision": revision}


def test_take_back_while_waiting_for_approvals(api_room):
    service, env = api_room
    app, base, auth = begin(service)
    wid = base.split("/")[-1]
    requests = drafts(service.events(wid))
    assert service.receipt(wid)["state"] == "granting"
    check_success(app, base, auth, env)
    assert service.receipt(wid)["state"] == "done"
    assert not service._room(wid).worker.is_alive()
    assert len(env.decisions) == len(requests)
    assert all(not decision.approve for decision in env.decisions.values())


def test_boot_timeout_is_retryable(api_room, monkeypatch):
    service, env = api_room
    monkeypatch.setattr("services.workshop.service._TAKEBACK_WAIT", 0.05, raising=False)
    resume = Event()
    boot = env.boot

    def paused():
        assert resume.wait(5)
        return boot()

    env.boot = paused
    app, base, auth = begin(service)
    wid = base.split("/")[-1]
    try:
        headers, result = call(app, "POST", base + "/takeback", 503, auth=auth)
        assert result["error"] == "busy" and "Retry-After" in headers
        assert service.receipt(wid)["state"] == "granting"
        assert not any(c[0] == "take_back" for c in env.calls)
    finally:
        resume.set()
    for request in drafts(service.events(wid)):
        service.approve(wid, request)
    service.wait_for_jobs(wid, 3)
    assert service.receipt(wid)["state"] == "ready"
    check_success(app, base, auth, env)
