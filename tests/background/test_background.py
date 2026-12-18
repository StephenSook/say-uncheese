import secrets

import pytest

from services.background.server import BackgroundApp
from services.picture.server import PictureApp
from tests.picture.wsgi import counters, paused_download, request


def test_background_survives_picture_takeback(tmp_path, monkeypatch):
    admin = secrets.token_hex()
    monkeypatch.setenv("PICTURE_ADMIN_TOKEN", admin)
    picture = PictureApp(tmp_path, chunk_size=2)
    background = BackgroundApp(tmp_path)
    picture.put("snow.png", b"portrait")
    background.put("snow.png", b"snow")
    stream = paused_download(picture, "/p/snow.png", helper="elf")
    assert next(stream) == b"po"
    request(picture, "/admin/snow.png/takeback", method="POST", auth=admin)
    request(picture, "/p/snow.png", 410, helper="elf")
    assert b"".join(request(background, "/b/snow.png", helper="elf")) == b"snow"
    assert b"".join(stream) == b"rtrait"
    request(background, "/p/snow.png", 404, helper="elf")
    request(picture, "/b/snow.png", 404, helper="elf")


def test_background_has_its_own_admin_and_no_takeback(tmp_path, monkeypatch):
    admin = secrets.token_hex()
    other = secrets.token_hex()
    monkeypatch.setenv("BACKGROUND_ADMIN_TOKEN", admin)
    monkeypatch.setenv("PICTURE_ADMIN_TOKEN", other)
    app = BackgroundApp(tmp_path, chunk_size=2)
    app.put("card", b"snow")
    request(app, "/health")
    request(app, "/admin/card/takeback", 404, method="POST", auth=admin)
    for credential in (None, other):
        request(app, "/admin/card/counters", 401, auth=credential)
        request(app, "/admin/card/purge", 401, method="POST", auth=credential)

    def write(chunk):
        if chunk == b"ow":
            raise BrokenPipeError
        assert chunk == b"sn"

    with pytest.raises(BrokenPipeError):
        request(app, "/b/card", helper="elf", write=write)
    report = counters(app, admin)
    assert report["helpers"]["elf"] == {
        "requests": 1,
        "bytes_sent": 2,
        "completed": 0,
        "closed_first": "client",
    }
    request(app, "/admin/card/purge", method="POST", auth=admin)
    request(app, "/b/card", 410, helper="elf")
    assert counters(app, admin) == report


def test_background_validates_name_size_and_helper(tmp_path):
    app = BackgroundApp(tmp_path, max_bytes=4)
    with pytest.raises(ValueError, match="asset_id"):
        app.put("../snow", b"snow")
    with pytest.raises(ValueError, match="max_bytes"):
        app.put("snow", b"large")
    app.put("snow", b"snow")
    for helper in (None, "bad id"):
        error = b"".join(request(app, "/b/snow", 400, helper=helper))
        assert b"X-Helper-Id" in error
    request(app, "/b/snow", 405, method="POST")
    assert b"".join(request(app, "/b/snow", helper="elf")) == b"snow"
