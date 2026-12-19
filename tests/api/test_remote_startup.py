"""The VM API starts with a session credential and no gateway code."""

import os
import subprocess
import sys
from pathlib import Path

import pytest


def test_remote_process(tmp_path, monkeypatch):
    monkeypatch.setenv("REQUESTY_API_KEY", "parent-only")
    unit = Path(__file__).resolve().parents[2] / "deploy/systemd/say-uncheese-api.service"
    text = unit.read_text()
    assert "requesty" not in text.lower()
    assert "PassEnvironment=" not in text
    assert "EnvironmentFile=/etc/say-uncheese/api.env" in text
    env = dict(
        line.removeprefix("Environment=").split("=", 1)
        for line in text.splitlines()
        if line.startswith("Environment=")
    )
    # Stand in for api.env and the unit's credential directory.
    env["SAY_UNCHEESE_PAGE_ORIGIN"] = "https://page.example.org"
    env["CREDENTIALS_DIRECTORY"] = str(tmp_path)
    program = """
import os
assert "REQUESTY_API_KEY" not in os.environ, "inherited worker credential"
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
assert app.service.path == "/run/say-uncheese/worker.sock"
assert "services.workshop.live" not in sys.modules
assert "REQUESTY_API_KEY" not in os.environ
assert "SAY_UNCHEESE_SESSION_KEY" not in os.environ
shutdown(app)
"""
    assert "REQUESTY_API_KEY" in os.environ
    command = [sys.executable, "-B", "-c", program]
    inherited = subprocess.run(command, capture_output=True)
    assert inherited.returncode != 0 and b"inherited worker credential" in inherited.stderr
    result = subprocess.run(command, env=env, capture_output=True)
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
