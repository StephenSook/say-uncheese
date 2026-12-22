"""Check the live test harness without opening sockets."""

import hashlib
import io
import sys
import tarfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest


def test_only_addresses_change():
    from deploy.tests import caddy_behaviour as check

    template = Path(__file__).resolve().parents[1] / "Caddyfile.tmpl"
    rendered = template.read_bytes().replace(b"${VM_HOST}", b"example.test")
    local = check.local_config()
    for host, port in [("", 18080), ("api.", 18081), ("pictures.", 18090), ("backgrounds.", 18092)]:
        address = f"http://127.0.0.1:{port}".encode()
        assert local.count(address) == 1
        local = local.replace(address, f"{host}example.test:443".encode())
    assert local == rendered


def test_verify_before_use(tmp_path):
    from deploy.tests import caddy_behaviour as check

    archive = tmp_path / "archive"
    archive.write_bytes(b"fixture")
    digest = hashlib.sha256(b"fixture").hexdigest()
    check.verify(archive, digest)
    archive.write_bytes(b"changed")
    with pytest.raises(ValueError, match="SHA-256"):
        check.verify(archive, digest)


def test_pinned_download(tmp_path, monkeypatch):
    from deploy.tests import caddy_behaviour as check

    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as archive:
        binary = tarfile.TarInfo("caddy")
        binary.size = len(b"fixture")
        archive.addfile(binary, io.BytesIO(b"fixture"))
    digest = hashlib.sha256(data.getvalue()).hexdigest()
    urls = []

    def download(url, timeout):
        urls.append(url)
        return io.BytesIO(data.getvalue())

    monkeypatch.setattr(check, "urlopen", download)
    with pytest.raises(ValueError, match="SHA-256"):
        check.download(tmp_path, "1.2.3", "")
    assert not urls
    with pytest.raises(ValueError, match="SHA-256"):
        check.download(tmp_path, "1.2.3", "0" * 64)
    assert not (tmp_path / "caddy").exists()
    assert check.download(tmp_path, "1.2.3", digest).read_bytes() == b"fixture"
    assert (
        urls
        == [
            "https://github.com/caddyserver/caddy/releases/download/v1.2.3/caddy_1.2.3_linux_amd64.tar.gz"
        ]
        * 2
    )
    target = tmp_path / "bin"
    monkeypatch.setattr(sys, "argv", ["check", "--install-to", str(target)])
    monkeypatch.setattr(check, "DEPLOY", tmp_path)
    lock = tmp_path / "caddy.lock"
    lock.write_text(f'version = "1.2.3"\nsha256 = "{digest}"\n')
    check.main()
    assert (target / "caddy").read_bytes() == b"fixture"
    assert (target / "caddy").stat().st_mode & 0o100
    lock.write_text('version = "1.2.3"\nsha256 = "' + "0" * 64 + '"\n')
    with pytest.raises(ValueError, match="SHA-256"):
        check.main()
    assert (target / "caddy").read_bytes() == b"fixture"


@pytest.mark.parametrize("misroute", [False, True])
def test_both_origins(monkeypatch, misroute):
    from deploy.tests import caddy_behaviour as check

    stubs = {}
    requests = {port: [] for port in check.SITES.values()}

    def server(address, handler):
        stub = MagicMock()
        stubs[address[1]] = stub.__enter__.return_value
        return stub

    def connect(host, port, timeout):
        client = MagicMock()
        prefix, upstream = {18090: ("p", 8090), 18092: ("b", 8092)}.get(port, ("api", 8080))

        def send(method, path, **kwargs):
            if method == "OPTIONS":
                response = client.getresponse.return_value.__enter__.return_value
                response.status = 204
                response.getheader.return_value = kwargs["headers"]["Origin"]
                return
            requests[port].append((method, path))
            allowed = (method == "GET" and path in ("/health", "/version")) or (
                method in ("GET", "HEAD") and path == f"/{prefix}/x"
            )
            if upstream == 8080:
                allowed = (method, path) in check.api_cases()[0]
            if allowed:
                stubs[8090 if misroute else upstream].hits.append((method, path))
            client.getresponse.return_value.__enter__.return_value.status = 200 if allowed else 404

        client.request.side_effect = send
        return client

    monkeypatch.setattr(sys, "argv", ["check", "--installed"])
    monkeypatch.setattr(check, "HTTPServer", server)
    monkeypatch.setattr(check, "HTTPConnection", connect)
    monkeypatch.setattr(check, "configure", lambda *args: "config")
    process = MagicMock()
    process.return_value.__enter__.return_value.poll.return_value = None
    monkeypatch.setattr(check.subprocess, "Popen", process)
    monkeypatch.setattr(check.os, "environ", {})
    if misroute:
        with pytest.raises(AssertionError):
            check.main()
        return
    check.main()
    assert set(stubs) == {8080, 8090, 8092}
    assert ("GET", "/status.json") in requests[18080]
    room = "/v1/workshops/" + "a" * 16
    for sent in requests.values():
        for method in ("GET", "POST"):
            for path in (
                "/v1/owner/workshops",
                "/v1/owner/workshops/",
                "/v1%2Fowner/workshops",
                f"{room}/photo",
                f"{room}/photo/",
                f"{room}//photo",
            ):
                assert (method, path) in sent
    allowed, denied = check.api_cases()
    assert requests[18081] == allowed + denied
    assert ("POST", "/v1/workshops") in allowed
    assert ("GET", "/v1/workshops") in denied
    for port, prefix, other in [(18090, "p", "b"), (18092, "b", "p")]:
        allowed, denied = check.cases(prefix, other)
        assert requests[port] == allowed + denied
        assert ("GET", f"/{prefix}/x") in allowed and ("GET", "/version") in allowed
        assert ("DELETE", f"/{prefix}/x") in denied and ("POST", "/version") in denied


def test_reject_false_positives():
    from deploy.tests import caddy_behaviour as check

    check.check_response(("GET", "/health"), 200, [("GET", "/health")])
    check.check_response(("GET", "/admin/a/counters"), 404, [])
    with pytest.raises(AssertionError):
        check.check_response(("GET", "/health"), 200, [])
    with pytest.raises(AssertionError):
        check.check_response(("GET", "/admin/a/counters"), 404, [("GET", "/admin/a/counters")])
    with pytest.raises(AssertionError):
        check.check_response(("POST", "/p/x"), 405, [])


def test_api_fixture_covers_routes():
    from deploy.tests import caddy_behaviour as check
    from services.api.routes import ROUTES

    allowed, denied = check.api_cases()
    assert len(allowed) == len(ROUTES)
    for route in ROUTES:
        assert any(
            method == route.method and route.match(path.split("?")[0]) for method, path in allowed
        )
    assert ("GET", "/version") in denied
    assert ("GET", "/v1/workshops/short/events") in denied


def test_preflight_rejects_missing_cors(monkeypatch):
    from deploy.tests import caddy_behaviour as check

    client = MagicMock()
    response = client.getresponse.return_value.__enter__.return_value
    response.status = 204
    response.getheader.return_value = None
    monkeypatch.setattr(check, "HTTPConnection", lambda *args, **kwargs: client)
    with pytest.raises(AssertionError, match="preflight"):
        check.preflight()
