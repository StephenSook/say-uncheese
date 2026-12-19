"""The VM API starts with a session credential and no gateway code."""

import subprocess
import sys

import pytest


def test_remote_process(tmp_path):
    program = """
import os
import sys
from pathlib import Path
from unittest.mock import patch

from services.api.__main__ import build_app, shutdown
from services.api.remote import RemoteWorkshops

def read(path):
    assert path == Path(os.environ["CREDENTIALS_DIRECTORY"]) / "session-key"
    return bytes(48)

with patch.object(Path, "read_bytes", read):
    app = build_app()
assert isinstance(app.service, RemoteWorkshops)
assert app.service.path == "test.sock"
assert "services.workshop.live" not in sys.modules
assert "REQUESTY_API_KEY" not in os.environ
assert "SAY_UNCHEESE_SESSION_KEY" not in os.environ
shutdown(app)
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", program],
        env={
            "SAY_UNCHEESE_ENVIRONMENT": "live",
            "SAY_UNCHEESE_WORKER_SOCKET": "test.sock",
            "SAY_UNCHEESE_PAGE_ORIGIN": "https://page.example.org",
            "CREDENTIALS_DIRECTORY": str(tmp_path),
        },
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr


def test_remote_missing_session_key(tmp_path, monkeypatch):
    from services.api.__main__ import build_app

    monkeypatch.setenv("SAY_UNCHEESE_ENVIRONMENT", "live")
    monkeypatch.setenv("SAY_UNCHEESE_WORKER_SOCKET", "test.sock")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    with pytest.raises(ValueError, match="session-key"):
        build_app()


def test_empty_socket_setting_cannot_select_local_workshops(monkeypatch):
    from services.api.__main__ import build_app

    monkeypatch.setenv("SAY_UNCHEESE_ENVIRONMENT", "live")
    monkeypatch.setenv("SAY_UNCHEESE_WORKER_SOCKET", "")
    monkeypatch.delenv("SAY_UNCHEESE_SESSION_KEY", raising=False)
    with pytest.raises(ValueError, match="SAY_UNCHEESE_WORKER_SOCKET"):
        build_app()
