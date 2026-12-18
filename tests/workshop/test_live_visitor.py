"""Check the live test's visitor and assertions without starting a gateway."""

import secrets
from contextlib import closing

import pytest

from services.api.app import ApiApp
from services.api.session import Sessions
from services.workshop.config import Config
from services.workshop.service import Workshops
from tests.api.test_app import ORIGIN
from tests.workshop.doubles import RecordingEnvironment


@pytest.mark.parametrize("missing", [False, True])
def test_rehearse_visitor(tmp_path, missing):
    from tests.live.test_live_workshop import run_workshop

    helpers = ["helper-1", "helper-2", "helper-3"]
    events = [{"event": "takeback.committed"}, {"event": "origin.closed_to_new_requests"}]
    for helper in helpers:
        events.extend(
            {"event": name, "helper": helper}
            for name in ("policy.loaded", "download.none_open", "fetch.denied", "regrant.refused")
        )
    if missing:
        events.pop()
    env = RecordingEnvironment(helpers, b"card", {}, events)
    env.render_plain = lambda template: b"plain"
    config = Config(
        tmp_path / "origin", "picture.example.org", tmp_path / "evidence", approval_timeout=5
    )
    with closing(Workshops(config, env.factory)) as service:
        app = ApiApp(service, Sessions(secrets.token_bytes(32)), ORIGIN)
        if missing:
            with pytest.raises(AssertionError, match="helper-3"):
                run_workshop(app, timeout=10)
        else:
            assert run_workshop(app, timeout=10) is env
        assert set(env.decisions) == set(helpers)
        assert all(d.approve for d in env.decisions.values())
    assert env.stopped.wait(3)
