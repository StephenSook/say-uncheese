import io
import os
import secrets

import pytest

from services.background.server import BackgroundApp
from services.picture.server import PictureApp
from tests.picture.wsgi import ASSET, request


@pytest.mark.parametrize("failure", ["write", "short", "sync"])
def test_failed_put_leaves_id_available(tmp_path, monkeypatch, failure):
    app = PictureApp(tmp_path)
    real_open = io.open

    def open_for_partial_write(*args, **kwargs):
        file = real_open(*args, **kwargs)
        write = file.write

        def partial_write(data):
            size = write(data[:2])
            if failure == "write":
                raise OSError("disk full")
            return size

        file.write = partial_write
        return file

    def fail_sync(fd):
        [pending] = app.directory.iterdir()
        assert pending.read_bytes() == b"photo"
        assert os.path.samestat(pending.stat(), os.fstat(fd))
        assert not app._path(ASSET).exists()
        raise OSError("sync failed")

    with monkeypatch.context() as patch:
        if failure == "sync":
            patch.setattr(os, "fsync", fail_sync)
        else:
            patch.setattr(io, "open", open_for_partial_write)
        with pytest.raises(OSError):
            app.put(ASSET, b"photo")

    request(app, f"/p/{ASSET}", 404, helper="elf")
    assert list(app.directory.iterdir()) == []
    app.put(ASSET, b"photo")
    with pytest.raises(FileExistsError):
        app.put(ASSET, b"other")
    assert b"".join(request(app, f"/p/{ASSET}", helper="elf")) == b"photo"
    assert list(app.directory.iterdir()) == [app._path(ASSET)]


def test_pending_write_has_a_name_derived_from_the_id(tmp_path, monkeypatch):
    app = PictureApp(tmp_path)
    seen = []
    real_sync = os.fsync

    def sync(fd):
        seen.extend(app.directory.iterdir())
        real_sync(fd)

    monkeypatch.setattr(os, "fsync", sync)
    app.put(ASSET, b"photo")
    assert seen[0] == app._path(ASSET).with_suffix(".part")
    assert list(app.directory.iterdir()) == [app._path(ASSET)]


@pytest.mark.parametrize(
    ("origin", "action"),
    [(PictureApp, "takeback"), (PictureApp, "purge"), (BackgroundApp, "purge")],
)
def test_sync_before_success(tmp_path, monkeypatch, origin, action):
    app = origin(tmp_path)
    app.put(ASSET, b"image")
    path = app._path(ASSET)
    marker = path.with_suffix(".gone")
    admin = secrets.token_hex()
    monkeypatch.setenv(app.token_env, admin)
    env = {
        "REQUEST_METHOD": "POST",
        "PATH_INFO": f"/admin/{ASSET}/{action}",
        "HTTP_AUTHORIZATION": f"Bearer {admin}",
    }
    events = []
    real_sync = os.fsync

    def sync(fd):
        real_sync(fd)
        if os.path.samestat(os.fstat(fd), marker.stat()):
            events.append("marker")
        else:
            assert os.path.samestat(os.fstat(fd), app.directory.stat())
            assert path.exists() == (action == "takeback")
            events.append("directory")

    monkeypatch.setattr(os, "fsync", sync)
    app(env, lambda status, headers: events.append(status))
    assert events == ["marker", "directory", "200 OK"]
