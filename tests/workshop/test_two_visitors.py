"""Keep warmup and visitor admission under separate operator controls."""

import secrets
from contextlib import closing
from unittest.mock import Mock

import pytest

from services.api.app import ApiApp
from services.api.session import Sessions, SlotBusy
from services.workshop.config import Config
from services.workshop.service import Workshops
from tests.api.test_app import ORIGIN, ROOT, call, workshop
from tests.api.test_images import PNG


@pytest.mark.parametrize(
    "reason, text",
    [
        ("session", "session ends in at most 1 second."),
        ("idle", "stays idle"),
        ("starting", "getting ready"),
        ("cleanup", "closing"),
        ("paused", "paused"),
    ],
)
def test_slot_response(reason, text):
    service = Mock()
    service.create.side_effect = SlotBusy(reason, 1)
    app = ApiApp(service, Sessions(secrets.token_bytes(32)), ORIGIN)
    headers, error = call(app, "POST", ROOT, 503)
    assert headers["Retry-After"] == "1" and headers["X-Workshop-Reason"] == reason
    assert error["error"] == "busy" and text in error["fix"]


@pytest.mark.parametrize("ready", [False, True])
def test_kill_switch_stops_new_visits_and_warmup(tmp_path, ready):
    config = Config(tmp_path / "origin", "example.org", tmp_path / "rooms", ready_room=ready)
    config.evidence_root.mkdir()
    switch = config.evidence_root / "workshops.off"
    switch.touch()
    factory = Mock()
    with closing(Workshops(config, factory)) as rooms:
        app = ApiApp(rooms, Sessions(secrets.token_bytes(32)), ORIGIN)
        headers, error = call(app, "POST", ROOT, 503)
        assert headers["X-Workshop-Reason"] == "paused" and int(headers["Retry-After"]) > 0
        assert "paused" in error["fix"]
        factory.assert_not_called()
        (config.evidence_root / "ready-room.off").touch()
        switch.unlink()
        base, auth = workshop(app)
        switch.touch()
        call(app, "GET", base + "/receipt", auth=auth)


def test_abandoned_upload_expires_and_next_visitor_gets_new_room(tmp_path):
    config = Config(tmp_path / "origin", "example.org", tmp_path / "rooms")
    now = [0]
    factory = Mock(side_effect=lambda *_: Mock())
    with closing(Workshops(config, factory)) as rooms:
        app = ApiApp(rooms, Sessions(secrets.token_bytes(32), 60, lambda: now[0]), ORIGIN)
        base, auth = workshop(app)
        first = rooms._room(base.split("/")[-1])
        call(app, "POST", base + "/picture", auth=auth, body=PNG, CONTENT_TYPE="image/png")
        origin = rooms.origin._path(first.origin_id)
        assert origin.read_bytes() == PNG
        headers, _ = call(app, "POST", ROOT, 503)
        assert headers["X-Workshop-Reason"] == "session" and headers["Retry-After"] == "60"
        now[0] = 60
        rooms._deadline(first)
        with rooms._lock:
            assert rooms._lock.wait_for(lambda: first.wid not in rooms._rooms, 3)
        first.env.teardown.assert_called_once()
        assert not origin.exists() and not first.path.parent.exists()
        second, _ = workshop(app)
        assert rooms._room(second.split("/")[-1]).env is not first.env


def test_rehearse_live_pair(tmp_path):
    from tests.live.test_two_visitors import check_pair, check_pause
    from tests.workshop.test_ready_room import Factory

    config = Config(tmp_path / "origin", "example.org", tmp_path / "rooms", ready_room=True)
    factory = Factory()
    with closing(Workshops(config, factory)) as rooms:
        app = ApiApp(rooms, Sessions(secrets.token_bytes(32)), ORIGIN)
        check_pair(app)
        check_pause(app)
        assert len(factory.envs) == 2 and not rooms._switch.exists()
