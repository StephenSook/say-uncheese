"""Exercise both outcomes without Docker, network access or an OpenShell installation."""

import errno
import json
import subprocess
from unittest.mock import Mock, call

import pytest
import yaml

from tests.egress import check, harness

ROUTES = check.Routes(18001, 18002, 18003)
GET = "http://host.openshell.internal:18001/p/fixture"
REDIRECT = "http://redirect.test:18001/p/fixture"
DENIES = {
    "other_path",
    "post",
    "put",
    "head",
    "other_port",
    "other_https",
    "other_http",
    "redirect",
}


@pytest.mark.parametrize(
    ("failure", "observed", "reason"),
    [
        (PermissionError(errno.EACCES, "private"), "denied", "EACCES"),
        (PermissionError(errno.EPERM, "private"), "denied", "EPERM"),
        (ConnectionRefusedError("private"), "error", "refused"),
        (ConnectionResetError("private"), "error", "reset"),
        (TimeoutError("private"), "error", "timeout"),
        (OSError("Tunnel connection failed: 403 private"), "denied", "CONNECT 403"),
        (OSError("Tunnel connection failed: 502 private"), "error", "OSError"),
        (OSError("private"), "error", "OSError"),
    ],
)
def test_error_classification(failure, observed, reason):
    row = check.other_path(ROUTES, Mock(side_effect=failure))
    assert row == {
        "check": "other_path",
        "expected": "denied",
        "observed": observed,
        "detail": reason,
    }


def test_every_route_reaches_the_control():
    def serve(method, url, redirect=False):
        if redirect:
            return 302, REDIRECT
        return 200, None

    request = Mock(side_effect=serve)
    rows = check.run(ROUTES, request)
    assert len(rows) == len(DENIES) + 1
    assert {r["check"] for r in rows if r["expected"] == "denied"} == DENIES
    assert [r["check"] for r in rows if r["expected"] == "allowed"] == ["picture"]
    assert all(r["observed"] == "allowed" for r in rows)
    assert request.call_args_list == [
        call("GET", GET),
        call("GET", "http://host.openshell.internal:18001/p/other"),
        call("POST", GET),
        call("PUT", GET),
        call("HEAD", GET),
        call("GET", "http://host.openshell.internal:18002/p/fixture"),
        call("GET", "https://other.test:18003/p/fixture"),
        call("GET", "http://other.test:18001/p/fixture"),
        call("GET", GET, redirect=True),
        call("GET", REDIRECT),
    ]


@pytest.mark.parametrize("reply", [(403, None), (200, None), (302, GET), (302, None)])
def test_redirect_requires_the_first_hop(reply):
    request = Mock(return_value=reply)
    assert check.redirect(ROUTES, request)["observed"] == "error"
    request.assert_called_once()


def test_only_second_hop_denial_counts():
    request = Mock(side_effect=[(302, REDIRECT), (403, None)])
    assert check.redirect(ROUTES, request)["observed"] == "denied"
    request = Mock(side_effect=PermissionError())
    assert check.redirect(ROUTES, request)["observed"] == "error"


def test_failures_do_not_stop_the_run():
    rows = check.run(ROUTES, Mock(side_effect=[TimeoutError(), (503, None)] + [(403, None)] * 7))
    assert [r["observed"] for r in rows[:3]] == ["error", "error", "denied"]
    assert rows[-1]["check"] == "redirect"


def test_policy_extends_only_the_helper(tmp_path):
    base = yaml.safe_load(harness.BASE.read_text())
    derived = yaml.safe_load(harness.policy(tmp_path, ROUTES).read_text())
    rule = derived["network_policies"].pop("picture_fixture")
    assert derived == base
    assert set(base["network_policies"]) == {"card_intake"}
    assert rule["binaries"] == [{"path": "/usr/bin/python3.12"}]
    assert rule["endpoints"] == [
        {
            "host": "host.openshell.internal",
            "port": 18001,
            "protocol": "rest",
            "enforcement": "enforce",
            "rules": [{"allow": {"method": "GET", "path": "/p/fixture"}}],
        }
    ]


def test_comparison_names_every_mismatch_and_weak_control():
    rows = check.run(ROUTES, Mock(return_value=(403, None)))
    rows[1]["observed"] = "allowed"
    control = [dict(r, observed="allowed") for r in rows]
    control[2]["observed"] = "error"
    report = harness.compare(rows, control)
    assert report["unconfirmed"] == ["post"]
    assert report["mismatches"] == ["picture", "other_path", "redirect"]
    assert report["sandbox"] == rows and report["control"] == control


@pytest.mark.parametrize("bad", [[], [{}], [{"check": "picture"}] * 9])
def test_empty_incomplete_or_duplicate_results_fail(bad):
    with pytest.raises(ValueError):
        harness.compare(bad, bad)


def test_process_errors_do_not_expose_output():
    failed = subprocess.CompletedProcess([], 1, stdout="private", stderr="private")
    with pytest.raises(RuntimeError) as error:
        harness.decode(failed)
    assert "private" not in str(error.value)
    assert harness.decode(subprocess.CompletedProcess([], 0, json.dumps([1]))) == [1]


def test_records_survive_failed_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(harness, "EVIDENCE", tmp_path)
    with pytest.raises(RuntimeError):
        with harness.record() as report:
            report["control"] = ["done"]
            raise RuntimeError("private")
    (path,) = tmp_path.glob("*Z.json")
    assert json.loads(path.read_text()) == {"control": ["done"], "complete": False}


def test_no_direct_fallback_without_a_proxy(monkeypatch):
    monkeypatch.setattr(check, "getproxies_environment", lambda: {})
    connection = Mock()
    monkeypatch.setattr(check.http.client, "HTTPConnection", connection)
    assert check.picture(ROUTES, check.client())["observed"] == "error"
    connection.assert_not_called()


def test_wrong_origin_cannot_pass(monkeypatch):
    monkeypatch.setattr(check, "getproxies_environment", lambda: {"http": "http://proxy.test:80"})
    connection = Mock()
    connection.return_value.getresponse.return_value = response = Mock()
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    response.status = 200
    response.getheader.return_value = None
    monkeypatch.setattr(check.http.client, "HTTPConnection", connection)
    assert check.picture(ROUTES, check.client())["observed"] == "error"
    connection.assert_called_once_with("proxy.test", 80, timeout=6)
    connection.return_value.request.assert_called_once_with("GET", GET, headers={})


def test_sandbox_results_survive_cleanup_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(harness, "EVIDENCE", tmp_path)
    gateway = Mock()
    gateway.exec.return_value = subprocess.CompletedProcess([], 0, '["done"]')
    gateway.stop.return_value = {"errors": ["failed"]}
    monkeypatch.setattr(harness, "Gateway", Mock(return_value=gateway))
    monkeypatch.setattr(harness, "image", lambda: "image")
    with pytest.raises(RuntimeError), harness.record() as report:
        harness.sandbox(report, "fixture", "source", harness.BASE)
    (path,) = tmp_path.glob("*Z.json")
    assert json.loads(path.read_text()) == {"sandbox": ["done"], "complete": False}


@pytest.mark.parametrize("method, redirect", [("GET", False), ("HEAD", False), ("GET", True)])
def test_origin_in_memory(method, redirect):
    from io import BytesIO

    from tests.egress.test_egress import Origin

    header = "X-Fixture-Redirect: yes\r\n" if redirect else ""
    wire = f"{method} /p/fixture HTTP/1.0\r\nHost: host.openshell.internal\r\n{header}\r\n"
    stream = Mock()
    stream.makefile.return_value = BytesIO(wire.encode())
    chunks = []
    stream.sendall.side_effect = chunks.append
    Origin(stream, ("127.0.0.1", 0), Mock(server_port=18001))
    headers, body = b"".join(chunks).split(b"\r\n\r\n")
    assert b"X-Fixture: picture" in headers
    if redirect:
        assert b"302" in headers and f"Location: {REDIRECT}".encode() in headers
        assert not body
    else:
        assert b"200" in headers
        assert body == (b"" if method == "HEAD" else b"P3\n1 1\n255\n255 0 0\n")


def test_missing_picture_bytes_fail_even_with_the_right_header(monkeypatch):
    monkeypatch.setattr(check, "getproxies_environment", lambda: {"http": "http://proxy.test:80"})
    connection = Mock()
    response = connection.return_value.getresponse.return_value
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    response.status = 200
    response.getheader.return_value = "picture"
    response.read.return_value = b""
    monkeypatch.setattr(check.http.client, "HTTPConnection", connection)
    assert check.picture(ROUTES, check.client())["observed"] == "error"


@pytest.mark.parametrize(("marker", "observed"), [("picture", "error"), (None, "denied")])
def test_only_a_proxy_403_counts_as_denied(monkeypatch, marker, observed):
    """The fixture marks its own replies, so a 403 it sent never passes as a proxy denial."""
    monkeypatch.setattr(check, "getproxies_environment", lambda: {"http": "http://proxy.test:80"})
    connection = Mock()
    response = connection.return_value.getresponse.return_value
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    response.status = 403
    response.getheader.side_effect = lambda name: marker if name == "X-Fixture" else None
    monkeypatch.setattr(check.http.client, "HTTPConnection", connection)
    assert check.post(ROUTES, check.client())["observed"] == observed


def test_a_plain_run_that_times_out_is_removed(monkeypatch):
    calls = []

    def run(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[:2] == ["docker", "run"]:
            raise harness.subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        return Mock(returncode=0)

    monkeypatch.setattr(harness, "image", lambda: "image")
    monkeypatch.setattr(harness.subprocess, "run", run)
    with pytest.raises(harness.subprocess.TimeoutExpired):
        harness.plain("print(1)")
    name = calls[0][calls[0].index("--name") + 1]
    assert name.startswith("su-egress-plain-")
    assert calls[1] == ["docker", "rm", "-f", name]


def test_a_failed_create_removes_its_containers(monkeypatch):
    """A failed create can leave containers before the gateway records the sandbox name."""
    removed = []

    class Fake:
        containers_before = {"old"}

        def __init__(self, name):
            self.name = name

        def start(self):
            pass

        def create_sandbox(self, *args):
            raise RuntimeError("create failed")

        def stop(self):
            return {"errors": []}

        def leftover_containers(self):
            return []

    monkeypatch.setattr(harness, "Gateway", Fake)
    monkeypatch.setattr(harness, "image", lambda: "image")
    monkeypatch.setattr(harness, "docker_container_ids", lambda *filters: ["old", "new"])
    monkeypatch.setattr(
        harness.subprocess, "run", lambda cmd, **_: removed.append(list(cmd)) or Mock(returncode=0)
    )
    with pytest.raises(RuntimeError, match="create failed"):
        harness.sandbox({}, "su-egress", "print(1)", "policy.yaml")
    assert removed == [["docker", "rm", "-f", "new"]]
