import secrets

import pytest

from services.background.server import BackgroundApp
from services.picture.server import PictureApp
from tests.picture.wsgi import ASSET, counters, paused_download, request


def test_background_survives_picture_takeback(tmp_path, monkeypatch):
    admin = secrets.token_hex()
    monkeypatch.setenv("PICTURE_ADMIN_TOKEN", admin)
    picture = PictureApp(tmp_path, chunk_size=2)
    background = BackgroundApp(tmp_path)
    picture.put(ASSET, b"portrait")
    background.put(ASSET, b"snow")
    stream = paused_download(picture, f"/p/{ASSET}", helper="elf")
    assert next(stream) == b"po"
    request(picture, f"/admin/{ASSET}/takeback", method="POST", auth=admin)
    request(picture, f"/p/{ASSET}", 410, helper="elf")
    assert b"".join(request(background, f"/b/{ASSET}", helper="elf")) == b"snow"
    assert b"".join(stream) == b"rtrait"
    request(background, f"/p/{ASSET}", 404, helper="elf")
    request(picture, f"/b/{ASSET}", 404, helper="elf")


def test_background_has_its_own_admin_and_no_takeback(tmp_path, monkeypatch):
    admin = secrets.token_hex()
    other = secrets.token_hex()
    monkeypatch.setenv("BACKGROUND_ADMIN_TOKEN", admin)
    monkeypatch.setenv("PICTURE_ADMIN_TOKEN", other)
    app = BackgroundApp(tmp_path, chunk_size=2)
    app.put(ASSET, b"snow")
    request(app, "/health")
    request(app, f"/admin/{ASSET}/takeback", 404, method="POST", auth=admin)
    for credential in (None, other):
        request(app, f"/admin/{ASSET}/counters", 401, auth=credential)
        request(app, f"/admin/{ASSET}/purge", 401, method="POST", auth=credential)

    def write(chunk):
        if chunk == b"ow":
            raise BrokenPipeError
        assert chunk == b"sn"

    with pytest.raises(BrokenPipeError):
        request(app, f"/b/{ASSET}", helper="elf", write=write)
    report = counters(app, admin)
    assert report["helpers"]["elf"] == {
        "requests": 1,
        "bytes_sent": 2,
        "completed": 0,
        "closed_client": 1,
        "closed_server": 0,
        "closed_first": "client",
        "closed_ms": report["helpers"]["elf"]["closed_ms"],
    }
    request(app, f"/admin/{ASSET}/purge", method="POST", auth=admin)
    request(app, f"/b/{ASSET}", 410, helper="elf")
    after = counters(app, admin)
    assert after.pop("at_takeback")["helpers"] == report["helpers"]
    assert report.pop("at_takeback") is None and after == report


def test_background_validates_name_size_and_helper(tmp_path):
    app = BackgroundApp(tmp_path, max_bytes=4)
    with pytest.raises(ValueError, match="asset_id"):
        app.put("../snow", b"snow")
    with pytest.raises(ValueError, match="max_bytes"):
        app.put(ASSET, b"large")
    app.put(ASSET, b"snow")
    for helper in (None, "bad id"):
        error = b"".join(request(app, f"/b/{ASSET}", 400, helper=helper))
        assert b"X-Helper-Id" in error
    request(app, f"/b/{ASSET}", 405, method="POST")
    assert b"".join(request(app, f"/b/{ASSET}", helper="elf")) == b"snow"
