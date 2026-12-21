"""Run with an exclusive local live worker, as in test_live_workshop."""

import os
import secrets

import pytest

from eval.run_residue import wait_for_spare
from services.api.__main__ import build_app, shutdown
from services.api.session import Sessions
from services.workshop.live import LiveEnvironment
from tests.api.test_app import ROOT, call, workshop

pytestmark = pytest.mark.live


def check_pair(app):
    rooms = app.service
    now = [0]
    app.sessions = Sessions(secrets.token_bytes(32), clock=lambda: now[0])
    wait_for_spare(rooms)
    base, auth = workshop(app)
    wid = base.split("/")[-1]
    first = rooms._room(wid)
    call(app, "GET", base + "/receipt", auth=auth)
    # Hold the same activity lease as a visitor request. An idle tab would
    # correctly give the shorter idle estimate instead of the session limit.
    with rooms.activity(wid):
        headers, error = call(app, "POST", ROOT, 503)
        assert error["error"] == "busy" and "session ends" in error["fix"]
        assert headers["X-Workshop-Reason"] == "session"
        assert int(headers["Retry-After"]) > 0

    now[0] += first.remaining()
    rooms._expire()
    wait_for_spare(rooms)
    second, token = workshop(app)
    assert second != base
    call(app, "GET", base + "/receipt", 401, auth=auth)
    call(app, "GET", second + "/receipt", auth=token)
    last = rooms._room(second.split("/")[-1])
    assert last.env is not first.env and not first.path.parent.exists()
    return first.env, last.env


def check_pause(app):
    switch = app.service._switch
    switch.touch(exist_ok=False)
    try:
        headers, error = call(app, "POST", ROOT, 503)
        assert error["error"] == "busy" and "paused" in error["fix"]
        assert headers["X-Workshop-Reason"] == "paused"
        assert int(headers["Retry-After"]) > 0
    finally:
        switch.unlink()


def test_two_visitors_and_kill_switch(monkeypatch):
    if os.environ.get("SAY_UNCHEESE_LIVE") != "1":
        pytest.skip("Set SAY_UNCHEESE_LIVE=1 on the configured workshop worker.")
    assert "SAY_UNCHEESE_WORKER_SOCKET" not in os.environ
    monkeypatch.setenv("SAY_UNCHEESE_READY_ROOM", "1")
    app = build_app()
    try:
        first, second = check_pair(app)
        assert isinstance(first, LiveEnvironment) and isinstance(second, LiveEnvironment)
        assert first.gateway.state is None and second.healthy()
        check_pause(app)
    finally:
        shutdown(app)
