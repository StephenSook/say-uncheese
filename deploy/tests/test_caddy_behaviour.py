"""Check the live test harness without opening sockets."""

import hashlib
import io
import tarfile
from pathlib import Path

import pytest


def test_only_addresses_change():
    from deploy.tests import caddy_behaviour as check

    template = Path(__file__).resolve().parents[1] / "Caddyfile.tmpl"
    rendered = template.read_bytes().replace(b"${VM_HOST}", b"example.test")
    local = check.local_config()
    for host, port in [("", 18080), ("pictures.", 18090), ("backgrounds.", 18092)]:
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
