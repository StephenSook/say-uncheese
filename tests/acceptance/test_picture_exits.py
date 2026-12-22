"""Exercise picture metadata exits locally. No listener or client is needed."""

import os
import sys
from hashlib import sha256
from pathlib import Path

import pytest
import yaml

from services.picture.cli import main
from services.picture.server import PictureApp
from tests.picture.wsgi import ASSET, request

POLICY = Path(__file__).resolve().parents[2] / "policy"


def test_local_import(tmp_path, monkeypatch, capsys):
    source = tmp_path / "source"
    data = b"local fixture"
    source.write_bytes(data)
    monkeypatch.setattr(
        sys, "argv", ["picture", "put", "--root", str(tmp_path), "--file", str(source)]
    )
    main(PictureApp, 8090)
    verb, asset, digest = capsys.readouterr().out.split()
    assert (verb, digest) == ("put", sha256(data).hexdigest())
    saved = PictureApp(tmp_path)._path(asset)
    assert saved.read_bytes() == data
    assert saved.stat().st_mode & 0o777 == 0o600


def test_refuse_nonregular_file(tmp_path, monkeypatch, capsys):
    source = tmp_path / "pipe"
    os.mkfifo(source)
    monkeypatch.setattr(
        sys, "argv", ["picture", "put", "--root", str(tmp_path), "--file", str(source)]
    )
    with pytest.raises(SystemExit) as error:
        main(PictureApp, 8090)
    assert error.value.code != 0
    assert "Use a regular file." in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == [source]


def test_head_stops_at_withdrawal(tmp_path, monkeypatch):
    origin = PictureApp(tmp_path)
    data = b"local fixture"
    origin.put(ASSET, data)
    env = {"REQUEST_METHOD": "HEAD", "PATH_INFO": "/p/" + ASSET, "HTTP_X_HELPER_ID": "elf"}
    replies = []

    def start(status, headers):
        replies.append((status, dict(headers)))

    assert list(origin(env, start)) == []
    status, headers = replies.pop()
    assert status == "200 OK"
    assert headers["Content-Length"] == str(len(data))
    assert headers["Cache-Control"] == "private, no-store"
    monkeypatch.setenv(origin.token_env, "fixture")
    request(origin, f"/admin/{ASSET}/takeback", method="POST", auth="fixture")
    assert origin._path(ASSET).read_bytes() == data
    assert list(origin(env, start)) == []
    assert replies.pop()[0] == "410 Gone"


def test_policy_limits():
    base = yaml.safe_load((POLICY / "helper.base.yaml").read_text())
    boundary = yaml.safe_load((POLICY / "boundary/no-photo.yaml").read_text())
    intake = base.pop("network_policies")
    ceiling = boundary.pop("network_policies")
    assert base == boundary
    assert base["landlock"]["compatibility"] == "hard_requirement"
    assert base["filesystem_policy"]["read_write"] == ["/sandbox", "/tmp", "/dev/null"]
    assert set(intake) == {"card_intake"}
    background = ceiling.pop("backgrounds")
    (origin,) = background["endpoints"]
    assert origin["host"] == "backgrounds.34-139-149-224.sslip.io"
    assert origin["port"] == 443
    assert ceiling == intake
    for policy, binary, routes in (
        (
            intake["card_intake"],
            "/usr/local/libexec/say-uncheese/card-worker",
            [("GET", "/intake/*/plan"), ("POST", "/intake/*")],
        ),
        (background, "/usr/bin/python3.12", [("GET", "/b/*"), ("GET", "/health")]),
    ):
        assert policy["binaries"] == [{"path": binary}]
        (endpoint,) = policy["endpoints"]
        assert endpoint["protocol"] == "rest" and endpoint["enforcement"] == "enforce"
        assert endpoint["rules"] == [
            {"allow": {"method": method, "path": path}} for method, path in routes
        ]
