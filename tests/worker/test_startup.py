"""Check worker startup with a fake credential and a real private ledger."""

import os
import secrets
from pathlib import Path
from unittest.mock import patch

import pytest


@pytest.mark.parametrize("blank", [False, True])
def test_missing_credential(monkeypatch, tmp_path, blank):
    from services.worker.__main__ import build_service

    monkeypatch.setenv("SAY_UNCHEESE_ENVIRONMENT", "live")
    monkeypatch.setenv("SAY_UNCHEESE_MODEL_ROUTE", "requesty")
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    if blank:
        (tmp_path / "requesty-api-key").touch()
    with pytest.raises(ValueError, match="requesty-api-key"):
        build_service()


def test_worker_only_credential(tmp_path, monkeypatch, capsys):
    from services.worker.__main__ import build_service
    from services.worker.runtime import stop_workshops

    for name, value in {
        "ENVIRONMENT": "live",
        "ORIGIN_ROOT": str(tmp_path / "origin"),
        "EVIDENCE_ROOT": str(tmp_path / "evidence"),
        "PICTURE_ADMIN": "http://127.0.0.1:8090",
        "PICTURE_HOST": "pictures.example.org",
        "BACKGROUND_HOST": "backgrounds.example.org",
        "MODEL_ROUTE": "requesty",
    }.items():
        monkeypatch.setenv("SAY_UNCHEESE_" + name, value)
    monkeypatch.delenv("PICTURE_ADMIN_TOKEN", raising=False)
    admin = secrets.token_urlsafe()
    monkeypatch.setenv("CREDENTIALS_DIRECTORY", str(tmp_path))
    marker = secrets.token_hex()
    monkeypatch.setenv("REQUESTY_API_KEY", "")

    def read(path):
        if path == tmp_path / "picture.env":
            return f"PICTURE_ADMIN_TOKEN={admin}\n"
        assert path == tmp_path / "requesty-api-key"
        return marker + "\n"

    with patch.object(Path, "read_text", read):
        service = build_service()
    try:
        if (
            os.environ.get("REQUESTY_API_KEY") != marker
            or service.factory("room", tmp_path / "ledger.db").admin.token != admin
        ):
            pytest.fail("The hosted worker did not load its credential")
        service.create("room", None)
        asset = service.put_picture("room", b"picture")
        picture = service.origin._path(asset)
        assert picture.stat().st_mode & 0o777 == 0o640
        assert picture.read_bytes() == b"picture"
        files = [p for p in tmp_path.rglob("*") if p.is_file()]
        assert picture in files and any(p.name == "ledger.db" for p in files)
        if any(marker.encode() in path.read_bytes() for path in files):
            pytest.fail("Worker copied a private value into its state")
    finally:
        stop_workshops(service)
    out, err = capsys.readouterr()
    if marker in out + err:
        pytest.fail("Worker printed its credential")


def test_worker_sets_socket_mode_and_cleans_up(tmp_path, monkeypatch):
    from services.worker import __main__ as worker

    path = tmp_path / "worker.sock"
    monkeypatch.setenv("SAY_UNCHEESE_WORKER_SOCKET", str(path))
    monkeypatch.setenv("SAY_UNCHEESE_API_UID", "42")
    with (
        patch.object(worker, "WorkerServer") as factory,
        patch.object(worker, "build_service") as build,
        patch.object(worker.signal, "signal"),
        patch("services.worker.runtime.stop_workshops") as stop,
    ):
        server = factory.return_value.__enter__.return_value
        server.server_bind.side_effect = path.touch
        modes = []
        server.serve_forever.side_effect = lambda: modes.append(path.stat().st_mode & 0o777)
        worker.main()
        factory.assert_called_once_with(str(path), build.return_value, 42, bind_and_activate=False)
        assert modes == [0o660]
        assert not path.exists()
        stop.assert_called_once_with(build.return_value)
