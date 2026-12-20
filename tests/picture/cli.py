"""Run the same command checks on both origins."""

import hashlib
import re
import runpy
import secrets
import select
import socket
import subprocess
import sys
from http.client import HTTPConnection
from unittest.mock import patch

import pytest

from tests.picture.wsgi import ASSET, request

DATA = b"test asset"


class OriginCLI:
    @pytest.fixture(autouse=True)
    def setup_cli(self, tmp_path, monkeypatch):
        self.module = f"services.{self.app.kind}"
        self.root = tmp_path / "state"
        self.root.mkdir()
        self.source = tmp_path / "source"
        self.source.write_bytes(DATA)
        self.command = [sys.executable, "-B", "-m", self.module]
        self.serve = ["serve", "--root", str(self.root)]
        monkeypatch.setenv(self.app.token_env, secrets.token_hex(16))

    def put(self, source, asset=ASSET):
        args = ["put", "--root", self.root, "--file", source]
        if asset is not None:
            args.extend(["--asset-id", asset])
        return subprocess.run(self.command + args, capture_output=True, text=True, timeout=5)

    def test_put(self, monkeypatch):
        monkeypatch.delenv(self.app.token_env)
        result = self.put(self.source)
        assert result.returncode == 0, result.stderr
        assert result.stdout == f"put {ASSET} {hashlib.sha256(DATA).hexdigest()}\n"
        assert not result.stderr
        assert b"".join(request(self.app(self.root), self.app.prefix + ASSET, helper="a")) == DATA

    @pytest.mark.parametrize("asset", [None, "auto"])
    def test_auto_id(self, asset):
        result = self.put(self.source, asset)
        assert result.returncode == 0
        _, generated, digest = result.stdout.split()
        assert re.fullmatch(r"[A-Za-z0-9_-]{32}", generated)
        assert digest == hashlib.sha256(DATA).hexdigest()
        assert (
            b"".join(request(self.app(self.root), self.app.prefix + generated, helper="a")) == DATA
        )

    @pytest.mark.parametrize("asset", ["a" * 21, ASSET + ".jpg"])
    def test_refuse_id(self, asset):
        result = self.put(self.source, asset)
        assert result.returncode != 0
        assert "--asset-id" in result.stderr and "22" in result.stderr
        assert not result.stdout and not list(self.root.iterdir())

    def test_generated_prefix(self, monkeypatch, capsys):
        args = [self.module, "put", "--root", str(self.root), "--file", str(self.source)]
        monkeypatch.setattr(sys, "argv", args)
        candidates = ["_" + "a" * 31, "-" + "a" * 31, "1-" + "a" * 30]
        generated = candidates[-1] if self.app.kind == "picture" else candidates[0]
        with patch("secrets.token_urlsafe", side_effect=candidates) as generate:
            runpy.run_module(self.module, run_name="__main__")
        generate.assert_called_with(24)
        assert capsys.readouterr().out.split()[1] == generated
        app = self.app(self.root)
        assert b"".join(request(app, app.prefix + generated, helper="a")) == DATA

    def test_refuse_wrong_owner(self, monkeypatch, capsys):
        args = [self.module, "put", "--root", str(self.root), "--file", str(self.source)]
        monkeypatch.setattr(sys, "argv", [*args, "--asset-id", ASSET])
        monkeypatch.setattr("os.geteuid", lambda: self.root.stat().st_uid + 1)
        with pytest.raises(SystemExit) as error:
            runpy.run_module(self.module, run_name="__main__")
        assert error.value.code != 0
        assert f"sudo -u uncheese-{self.app.kind} " in capsys.readouterr().err
        assert not list(self.root.iterdir())

    @pytest.mark.parametrize("problem", ["symlink", "max_bytes"])
    def test_refuse_file(self, tmp_path, problem):
        path = tmp_path / "input"
        if problem == "symlink":
            path.symlink_to(self.source)
        else:
            with path.open("wb") as file:
                file.truncate(self.app(self.root).max_bytes + 1)
        result = self.put(path)
        assert result.returncode != 0
        assert problem in result.stderr
        assert not result.stdout
        assert not list(self.root.iterdir())

    def run_serve(self, *args):
        with patch.object(sys, "argv", [self.module, *self.serve, *args]):
            runpy.run_module(self.module, run_name="__main__")

    @pytest.mark.parametrize("problem", ["missing", "short", "public", "hostname"])
    def test_refuse_serve(self, problem, monkeypatch, capsys):
        args = []
        expected = self.app.token_env
        if problem == "missing":
            monkeypatch.delenv(expected)
        elif problem == "short":
            monkeypatch.setenv(expected, secrets.token_hex(16)[:-1])
        else:
            args = ["--host", "0.0.0.0" if problem == "public" else "localhost"]
            expected = "--allow-public-bind"
        with patch("services.picture.server.make_server") as factory:
            with pytest.raises(SystemExit) as error:
                self.run_serve(*args)
            assert error.value.code != 0
            factory.assert_not_called()
        output = capsys.readouterr()
        assert expected in output.err
        assert not output.out

    @pytest.mark.parametrize("host", ["127.0.0.1", "::1", "0.0.0.0"])
    def test_ready(self, host, capsys):
        extra = [] if host == "127.0.0.1" else ["--host", host]
        if host == "0.0.0.0":
            extra.append("--allow-public-bind")
        with patch("services.picture.server.make_server") as factory:
            server = factory.return_value.__enter__.return_value
            server.server_port = self.port
            pace = ("--max-transfer-seconds", "1.5", "--hold-seconds", "2.5")
            self.run_serve(*extra, *self.options, *pace)
            server.serve_forever.assert_called_once()
        address, port, app, cls, _ = factory.call_args.args
        assert (address, port) == (host, self.port)
        assert cls.address_family == (socket.AF_INET6 if host == "::1" else socket.AF_INET)
        assert capsys.readouterr().out == f"listening on {host}:{self.port}\n"
        assert isinstance(app, self.app)
        assert (app.max_transfer_seconds, app.hold_seconds) == (1.5, 2.5)
        if self.options:
            assert (app.delay, app.chunk_size) == (0.25, 2)
        assert b"".join(request(app, "/health")) == b"ok"

    def test_head(self):
        app = self.app(self.root)
        app.put(ASSET, DATA)
        env = {"REQUEST_METHOD": "HEAD", "PATH_INFO": app.prefix + ASSET}
        assert not request(app, env["PATH_INFO"], 400, method="HEAD")
        env["HTTP_X_HELPER_ID"] = "a"
        headers = []
        assert not list(app(env, lambda status, pairs: headers.append((status, dict(pairs)))))
        [(status, fields)] = headers
        assert status == "200 OK"
        assert fields["Content-Length"] == str(len(DATA))
        assert not app.counts

    @pytest.mark.live
    def test_loopback(self):
        assert self.put(self.source).returncode == 0
        args = self.command + self.serve + ["--port", "0"]
        with subprocess.Popen(args, stdout=subprocess.PIPE, text=True) as worker:
            try:
                assert select.select([worker.stdout], [], [], 5)[0]
                line = worker.stdout.readline()
                assert line.startswith("listening on 127.0.0.1:")
                port = int(line.rsplit(":", 1)[1])
                path = self.app.prefix + ASSET
                for url, headers, status, body in [
                    ("/health", {}, 200, b"ok"),
                    (path, {}, 400, None),
                    (path, {"X-Helper-Id": "a"}, 200, DATA),
                ]:
                    client = HTTPConnection("127.0.0.1", port, timeout=5)
                    try:
                        client.request("GET", url, headers=headers)
                        with client.getresponse() as response:
                            assert response.status == status
                            if body is not None:
                                assert response.read() == body
                    finally:
                        client.close()
            finally:
                worker.terminate()
                worker.wait(timeout=5)
