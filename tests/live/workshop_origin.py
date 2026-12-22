"""Give a CI visit its own picture server. Local visits use the configured worker."""

import os
import secrets
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from wsgiref.simple_server import make_server

from services.picture.server import PictureApp, _QuietHandler, _response, _ThreadedServer
from tests.api.test_app import ORIGIN


def picture_gets(origin):
    """The public listener shares counters with the private one, never its admin routes."""

    def public(environ, start_response):
        if environ["REQUEST_METHOD"] == "GET" and environ["PATH_INFO"].startswith("/p/"):
            return origin(environ, start_response)
        return _response(start_response, "404 Not Found")

    return public


def configure(monkeypatch, root):
    # The real API and admin endpoint authenticate locally with fresh values per test.
    monkeypatch.setenv("SAY_UNCHEESE_SESSION_KEY", secrets.token_urlsafe(32))
    monkeypatch.setenv("PICTURE_ADMIN_TOKEN", secrets.token_urlsafe(32))
    monkeypatch.setenv("SAY_UNCHEESE_ENVIRONMENT", "live")
    monkeypatch.setenv("SAY_UNCHEESE_PAGE_ORIGIN", ORIGIN)
    monkeypatch.setenv("SAY_UNCHEESE_ORIGIN_ROOT", str(root / "origin"))
    monkeypatch.setenv("SAY_UNCHEESE_EVIDENCE_ROOT", str(root / "evidence"))
    monkeypatch.setenv("SAY_UNCHEESE_PICTURE_ADMIN", "http://127.0.0.1:8090")
    monkeypatch.setenv("SAY_UNCHEESE_BACKGROUND_HOST", "backgrounds.example.org")


@contextmanager
def _listen(app, port):
    with make_server("127.0.0.1", port, app, _ThreadedServer, _QuietHandler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield
        finally:
            server.shutdown()
            thread.join()


@contextmanager
def workshop_origin(monkeypatch):
    if os.environ.get("CI") != "true":
        yield
        return
    assert os.environ["SAY_UNCHEESE_MODEL_ROUTE"] == "ollama"
    assert "REQUESTY_API_KEY" not in os.environ
    # The runner workspace and RUNNER_TEMP can both be under HOME. Config forbids that.
    with TemporaryDirectory(dir="/tmp") as directory:
        root = Path(directory)
        configure(monkeypatch, root)
        origin = PictureApp(root / "origin")
        with _listen(origin, 8090), _listen(picture_gets(origin), 8094):
            yield
