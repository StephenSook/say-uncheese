"""Check one hosted warm turn and a deliberate refusal on a configured worker."""

import json
import os
import socket
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from http.client import HTTPConnection

import pytest

from services.ledger import Ledger
from services.picture.server import PictureApp
from services.workshop.live import LiveEnvironment, LiveSettings
from tests.api.test_images import PNG

pytestmark = pytest.mark.live


def test_hosted_model_payload(tmp_path, pytestconfig):
    if os.environ.get("SAY_UNCHEESE_LIVE") != "1":
        if pytestconfig.getoption("markexpr"):
            pytest.fail("Set SAY_UNCHEESE_LIVE=1 to run the hosted payload check.")
        pytest.skip("Needs a live workshop worker.")
    settings = replace(LiveSettings.from_env(), helper_count=1)
    if settings.model_route.provider_id != "requesty":
        pytest.fail("Select SAY_UNCHEESE_MODEL_ROUTE=requesty for this test.")

    # Give this turn a private origin and ledger. Boot runs the real warm turn.
    settings = replace(settings, config=replace(settings.config, origin_root=tmp_path / "origin"))
    picture = PictureApp(settings.config.origin_root)
    picture.put("payload-check-drawing-01", PNG)
    digest = sha256(PNG).hexdigest()
    path = tmp_path / "workshop" / "ledger.db"
    path.parent.mkdir(mode=0o700)
    with closing(Ledger(path)) as ledger:
        ledger.grant(digest)
    env = LiveEnvironment("payload-check", path, settings)
    address = ("127.0.0.1", settings.model_proxy_port)
    try:
        assert env.boot() == ["helper-1"]
        record = env.proxy.record
        rows = list(map(json.loads, record.read_text().splitlines()))
        assert any(
            row["method"] == "POST" and row["path"] == "/chat/completions" and row["body_bytes"]
            for row in rows
        )
        assert all(
            row["build_id"] == settings.build_id and row["verdict"] == "pass" for row in rows
        )
        (attempt,) = (env.root / "attempts").glob("*-helper-1")
        assert (attempt / record.name).read_bytes() == record.read_bytes()

        body = json.dumps({"messages": [{"role": "user", "content": digest}]}).encode()
        with closing(HTTPConnection(*address, timeout=10)) as client:
            client.request("POST", "/chat/completions", body, {"Content-Type": "application/json"})
            with client.getresponse() as response:
                assert response.status == 400
                assert json.load(response)["rule"] == "picture_digest"
        (refused,) = list(map(json.loads, record.read_text().splitlines()))[len(rows) :]
        assert refused["verdict"] == "picture_digest"
        assert refused["body_sha256"] == sha256(body).hexdigest()
        assert digest not in record.read_text()
    finally:
        env.teardown()
    assert env.proxy_server is None and not env.proxy_thread.is_alive()
    with socket.create_server(address):
        pass
