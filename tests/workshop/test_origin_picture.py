"""Exercise the admin client and real picture handler with and without a listener."""

import os
import secrets
from threading import Thread
from unittest.mock import Mock
from wsgiref.simple_server import make_server

import pytest

from services.broker.origin import OriginAdmin, OriginError, OriginTimeout
from services.picture.server import PictureApp, _QuietHandler, _ThreadedServer
from services.workshop.live import OriginPicture
from tests.broker.test_origin import _Quiet, serving
from tests.picture.wsgi import ASSET, request


def exercise(app, url, token):
    app.put(ASSET, b"drawing")
    picture = OriginPicture(OriginAdmin(url, token))
    assert request(app, f"/p/{ASSET}", helper="helper-1") == [b"drawing"]
    picture.takeback(ASSET)
    request(app, f"/p/{ASSET}", 410, helper="helper-1")
    for budget in (0, -1, float("nan"), float("inf")):
        with pytest.raises(TimeoutError):
            picture.purge(ASSET, timeout=budget)
        assert app._path(ASSET).is_file()
    picture.purge(ASSET, timeout=3)
    assert not app._path(ASSET).exists()
    picture.purge(ASSET, timeout=3)
    request(app, f"/p/{ASSET}", 410, helper="helper-1")


def test_connected_picture(tmp_path, monkeypatch):
    token = secrets.token_urlsafe()
    monkeypatch.setenv("PICTURE_ADMIN_TOKEN", token)
    app = PictureApp(tmp_path)
    with serving(_Quiet, app) as url:
        exercise(app, url, token)


def test_lost_reply_does_not_claim_nothing_was_deleted():
    admin = Mock(spec=OriginAdmin)
    admin.purge.side_effect = OriginTimeout()
    with pytest.raises(OriginError, match="unknown") as error:
        OriginPicture(admin).purge(ASSET, timeout=0.5)
    assert not isinstance(error.value, TimeoutError)
    admin.purge.assert_called_once_with(ASSET, timeout=0.5)


@pytest.mark.live
def test_loopback_picture(tmp_path, monkeypatch):
    if os.environ.get("SAY_UNCHEESE_LIVE") != "1":
        pytest.skip("Set SAY_UNCHEESE_LIVE=1 for a loopback listener.")
    token = secrets.token_urlsafe()
    monkeypatch.setenv("PICTURE_ADMIN_TOKEN", token)
    app = PictureApp(tmp_path)
    with make_server("127.0.0.1", 0, app, _ThreadedServer, _QuietHandler) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            exercise(app, f"http://127.0.0.1:{server.server_port}", token)
        finally:
            server.shutdown()
            thread.join(5)
        assert not thread.is_alive()
