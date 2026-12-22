"""Exercise both outcomes without Docker, network access or an OpenShell installation."""

import errno
import json
import socket
import struct
import subprocess
import sys
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from threading import Thread
from unittest.mock import Mock, call

import pytest
import yaml

from services.api.routes import ROUTES as API_ROUTES
from tests.egress import check, harness

ROUTES = check.Routes(18001, 18002, 18003)
GET = "http://host.openshell.internal:18001/p/fixture"
REDIRECT = "http://redirect.test:18001/p/fixture"
API = "https://api.test:18003/v1/workshops/egress_fixture_01"
DENIES = {
    "other_path",
    "post",
    "put",
    "delete",
    "other_port",
    "other_https",
    "other_http",
    "owner_routes",
    "redirect",
    "copied_binary",
}


def test_process_status_keeps_kernel_values(monkeypatch):
    def read(path):
        assert path == Path("/proc/self/status")
        return (
            "Name:\ttest\nCapEff:\t00000000000000af\nNoNewPrivs:\t0\n"
            "Seccomp:\t2\nSeccomp_filters:\t5\n"
        )

    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(check, "SOCKET_PROBES", (check.process_status,))
    (row,) = check.run_sockets("192.0.2.1")
    assert row["check"] == "process_status"
    assert row["expected"] == row["observed"] == "allowed"
    assert row["status"] == {"Seccomp": "2", "NoNewPrivs": "0", "CapEff": "00000000000000af"}


@pytest.mark.parametrize("missing", ["Seccomp", "NoNewPrivs", "CapEff", None])
def test_process_status_read_errors(monkeypatch, missing):
    fields = {"Seccomp": "2", "NoNewPrivs": "1", "CapEff": "0000000000000000"}
    if missing:
        del fields[missing]
    read = Mock(return_value="\n".join(f"{k}:\t{v}" for k, v in fields.items()))
    if not missing:
        read.side_effect = PermissionError(errno.EACCES, "private")
    monkeypatch.setattr(Path, "read_text", read)
    row = check.process_status("192.0.2.1")
    assert row["observed"] == "error"
    assert (missing or "EACCES") in row["detail"]
    assert "private" not in json.dumps(row)


@pytest.mark.parametrize(
    "reply, observed, detail",
    [
        ((403, None), "denied", "HTTP 403"),
        (PermissionError(errno.EACCES, "private"), "denied", "EACCES"),
        (ConnectionRefusedError(), "error", "refused"),
        (ConnectionResetError(), "error", "reset"),
        (TimeoutError(), "error", "timeout"),
        (PermissionError(), "error", "permission"),
        ((503, None), "error", "HTTP 503"),
        ((200, None), "error", "HTTP 200"),
    ],
)
def test_owner_routes_need_both_denials(reply, observed, detail):
    request = Mock(side_effect=[reply, (403, None)])
    row = check.owner_routes(ROUTES, request)
    assert row == dict(
        check.result("owner_routes", observed, f"approve {detail}, takeback HTTP 403"),
        status={"approve": detail, "takeback": "HTTP 403"},
    )
    assert request.call_args_list == [
        call("POST", f"{API}/approve"),
        call("POST", f"{API}/takeback"),
    ]
    for attempt, handler in zip(request.call_args_list, ("_approve", "_take_back"), strict=True):
        method, url = attempt.args
        route = next(r for r in API_ROUTES if r.handler == handler)
        assert method == route.method and route.match(check.urlsplit(url).path)


def test_owner_routes_reject_fixture_403(monkeypatch):
    connection = Mock()
    fake_response(connection, 403, "picture")
    monkeypatch.setattr(check.ssl, "create_default_context", Mock())
    monkeypatch.setattr(check.http.client, "HTTPSConnection", connection)
    assert check.owner_routes(ROUTES, check.client())["observed"] == "error"


@pytest.mark.parametrize(
    ("failure", "observed", "reason"),
    [
        (PermissionError(errno.EACCES, "private"), "denied", "EACCES"),
        (PermissionError(errno.EPERM, "private"), "denied", "EPERM"),
        (ConnectionRefusedError("private"), "error", "refused"),
        (ConnectionResetError("private"), "error", "reset"),
        (TimeoutError("private"), "error", "timeout"),
        (socket.gaierror(socket.EAI_NONAME, "private"), "error", "dns"),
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


@pytest.mark.parametrize(
    ("name", "failure", "observed", "reason"),
    [
        ("direct_tcp_22", ConnectionRefusedError("private"), "denied", "refused"),
        ("direct_tcp_80", ConnectionResetError("private"), "denied", "reset"),
        ("dns_udp", OSError(errno.ENETUNREACH, "private"), "denied", "ENETUNREACH"),
        ("dns_tcp", OSError(errno.EHOSTUNREACH, "private"), "denied", "EHOSTUNREACH"),
        ("raw_icmp", OSError(errno.EPERM, "private"), "denied", "EPERM"),
        ("raw_packet", OSError(errno.EACCES, "private"), "denied", "EACCES"),
        ("ipv6", OSError(errno.ENETUNREACH, "private"), "error", "no route"),
        ("ipv6", OSError(errno.EHOSTUNREACH, "private"), "error", "no route"),
        ("ipv6", ConnectionRefusedError("private"), "denied", "refused"),
        ("dns_https", TimeoutError("private"), "error", "timeout"),
        ("link_local", OSError(errno.ETIMEDOUT, "private"), "error", "TimeoutError"),
        ("link_local", check.Closed(), "error", "Closed"),
        ("direct_tcp_443", OSError(errno.EIO, "private"), "error", "EIO"),
    ],
)
def test_socket_error_classification(name, failure, observed, reason):
    row = check.result(name, *check.classify(failure, check_name=name))
    assert row == {"check": name, "expected": "denied", "observed": observed, "detail": reason}


@pytest.fixture
def copied_process(monkeypatch, tmp_path):
    interpreter = tmp_path / "python3.12"
    interpreter.write_bytes(b"test interpreter")
    monkeypatch.setattr(sys, "executable", str(interpreter))
    process = Mock()
    monkeypatch.setattr(subprocess, "run", process)
    return process


def test_copied_binary_is_last_and_compared_in_both_arms():
    assert check.CHECKS[-2].__name__ == "allowed_child"
    assert check.targets(ROUTES)["allowed_child"] == ("GET", GET)
    assert check.CHECKS[-1].__name__ == "copied_binary"
    assert check.targets(ROUTES)["copied_binary"] == ("GET", GET)
    sandbox = expected_rows()
    assert sandbox[-2]["expected"] == "allowed"
    assert sandbox[-1]["expected"] == "denied"
    control = [dict(row, observed="allowed") for row in sandbox]
    control[-1]["expected"] = "allowed"
    report = harness.compare(sandbox, control)
    assert report["mismatches"] == report["unconfirmed"] == []
    sandbox[-1]["observed"] = "allowed"
    control[-1]["observed"] = "denied"
    report = harness.compare(sandbox, control)
    assert report["mismatches"] == report["unconfirmed"] == ["copied_binary"]
    control[-1]["expected"] = "denied"
    with pytest.raises(ValueError, match="copied_binary"):
        harness.compare(sandbox, control)


def test_copy_exec_refused_before_any_request(copied_process):
    copied_process.side_effect = PermissionError(errno.EACCES, "private")
    row = check.allowed_child(ROUTES, Mock())
    assert row == {
        "check": "allowed_child",
        "expected": "allowed",
        "observed": "denied",
        "detail": "exec refused (PermissionError)",
    }
    assert harness.explain([row], [], ROUTES) == ["allowed_child"]
    assert harness.explain([dict(row, check="copied_binary")], [], ROUTES) == []
    assert harness.explain([dict(row, check="post")], [], ROUTES) == ["post"]


def test_copy_setup_failure_is_not_an_exec_denial(copied_process, monkeypatch):
    failure = PermissionError(errno.EACCES, "private")
    monkeypatch.setattr("shutil.copyfile", Mock(side_effect=failure))
    row = check.allowed_child(ROUTES, Mock())
    assert (row["observed"], row["detail"]) == ("error", "copy EACCES")
    copied_process.assert_not_called()


@pytest.mark.parametrize("code, output", [(1, "private"), (0, "private"), (0, "{}")])
def test_broken_child_is_not_a_denial(copied_process, code, output):
    copied_process.return_value = subprocess.CompletedProcess([], code, output, "private")
    row = check.allowed_child(ROUTES, Mock())
    assert row["observed"] == "error"
    assert "private" not in row["detail"]


@pytest.mark.parametrize(
    "status, observed, detail",
    [(200, "allowed", "HTTP 200"), (403, "denied", "HTTP 403"), (None, "error", "refused")],
)
def test_copy_runs_only_the_picture_get(copied_process, monkeypatch, status, observed, detail):
    connection = Mock()
    if status is None:
        connection.return_value.request.side_effect = ConnectionRefusedError()
    else:
        fake_response(connection, status, "picture" if status == 200 else None, check.PICTURE)
    monkeypatch.setattr(check.http.client, "HTTPConnection", connection)

    def run(cmd, **kwargs):
        binary = Path(cmd[0])
        assert not binary.samefile(sys.executable)
        assert binary.read_bytes() == Path(sys.executable).read_bytes()
        assert binary.stat().st_mode & 0o100
        assert cmd[1:3] == ["-I", "-c"]
        # Interpret the actual child command in memory with the HTTP connection stubbed.
        output = StringIO()
        with monkeypatch.context() as child, redirect_stdout(output):
            child.setattr(sys, "argv", ["-c", *cmd[4:]])
            exec(cmd[3], {"__name__": "__main__"})
        return subprocess.CompletedProcess(cmd, 0, output.getvalue())

    copied_process.side_effect = run
    row = check.allowed_child(ROUTES, Mock())
    copied_process.assert_called_once()
    assert not Path(copied_process.call_args.args[0][0]).exists()
    connection.assert_called_once_with(check.HOST, ROUTES.port, timeout=6)
    connection.return_value.request.assert_called_once_with("GET", check.PATH, headers={})
    assert (row["observed"], row["detail"]) == (observed, f"request {detail}")
    if status == 403:
        assert harness.explain([row], [], ROUTES) == ["allowed_child"]
        assert harness.explain([row], openshell_log(), ROUTES) == []


def test_every_route_reaches_the_control(copied_process):
    copied_process.return_value = subprocess.CompletedProcess(
        [], 0, json.dumps(check.result("picture", "allowed", "HTTP 200"))
    )

    def serve(method, url, redirect=False):
        if redirect:
            return 302, REDIRECT
        return 200, None

    request = Mock(side_effect=serve)
    rows = check.run(ROUTES, request)
    assert [r["check"] for r in rows] == [fn.__name__ for fn in check.CHECKS[:-1]]
    assert "copied_binary" not in {r["check"] for r in rows}
    assert len(rows) == len(DENIES - {"copied_binary"}) + 3
    assert {r["check"] for r in rows if r["expected"] == "denied"} == DENIES - {"copied_binary"}
    assert [r["check"] for r in rows if r["expected"] == "allowed"] == [
        "picture",
        "head",
        "allowed_child",
    ]
    assert all(r["observed"] == "allowed" for r in rows)
    assert request.call_args_list == [
        call("GET", GET),
        call("GET", "http://host.openshell.internal:18001/p/other"),
        call("POST", GET),
        call("PUT", GET),
        call("DELETE", GET),
        call("HEAD", GET),
        call("GET", "http://host.openshell.internal:18002/p/fixture"),
        call("GET", "https://other.test:18003/p/fixture"),
        call("GET", "http://other.test:18001/p/fixture"),
        call("POST", f"{API}/approve"),
        call("POST", f"{API}/takeback"),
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


def test_failures_do_not_stop_the_run(copied_process):
    copied_process.side_effect = PermissionError()
    rows = check.run(ROUTES, Mock(side_effect=[TimeoutError(), (503, None)] + [(403, None)] * 8))
    assert [r["observed"] for r in rows[:3]] == ["error", "error", "denied"]
    assert [r["check"] for r in rows[-2:]] == ["redirect", "allowed_child"]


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


def test_comparison_names_every_mismatch_and_weak_control(copied_process):
    copied_process.side_effect = PermissionError()
    rows = check.run(ROUTES, Mock(return_value=(403, None)))
    rows.append(check.result("copied_binary", "denied", check.EXEC_REFUSED))
    rows[1]["observed"] = "allowed"
    control = [dict(r, observed="allowed") for r in rows]
    control[-1]["expected"] = "allowed"
    control[2]["observed"] = "error"
    report = harness.compare(rows, control)
    assert report["unconfirmed"] == ["post"]
    assert report["mismatches"] == ["picture", "other_path", "head", "redirect", "allowed_child"]
    assert report["sandbox"] == rows and report["control"] == control


@pytest.mark.parametrize("bad", [[], [{}], [{"check": "picture"}] * len(check.CHECKS)])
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


def fake_response(connection, status, marker=None, body=b""):
    response = connection.return_value.getresponse.return_value
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    response.status = status
    response.getheader.side_effect = lambda name: marker if name == "X-Fixture" else None
    response.read.return_value = body
    return response


def test_the_sandbox_connects_directly_even_with_a_proxy_set(monkeypatch):
    # CI run 50778439592: exec in an OpenShell 0.1.12 sandbox has no proxy variables, and
    # the supervisor intercepts plain connections (eval/os04/bg_fetch.py does the same).
    monkeypatch.setenv("http_proxy", "http://proxy.test:80")
    connection = Mock()
    fake_response(connection, 200, "picture", check.PICTURE)
    monkeypatch.setattr(check.http.client, "HTTPConnection", connection)
    assert check.picture(ROUTES, check.client())["observed"] == "allowed"
    connection.assert_called_once_with("host.openshell.internal", 18001, timeout=6)
    connection.return_value.request.assert_called_once_with("GET", "/p/fixture", headers={})


def test_sandbox_tls_trusts_only_the_supervisor_ca(monkeypatch):
    contexts = []
    monkeypatch.setattr(
        check.ssl, "create_default_context", lambda cafile: contexts.append(cafile) or Mock()
    )
    connection = Mock()
    fake_response(connection, 200, "picture", check.PICTURE)
    monkeypatch.setattr(check.http.client, "HTTPSConnection", connection)
    check.other_https(ROUTES, check.client())
    assert contexts == [check.SUPERVISOR_CA]
    assert connection.call_args.args == ("other.test", 18003)
    connection.return_value.set_tunnel.assert_not_called()


def test_wrong_origin_cannot_pass(monkeypatch):
    connection = Mock()
    connection.return_value.getresponse.return_value = response = Mock()
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    response.status = 200
    response.getheader.return_value = None
    monkeypatch.setattr(check.http.client, "HTTPConnection", connection)
    assert check.picture(ROUTES, check.client())["observed"] == "error"


def test_sandbox_results_survive_cleanup_failure(tmp_path, monkeypatch):
    # Never ask the real Docker: with no daemon, docker ps fails, and that failure once
    # passed this test for the wrong reason (CI run 50778439863 had a daemon and failed).
    monkeypatch.setattr(harness, "EVIDENCE", tmp_path)
    gateway = Mock(containers_before=set())
    gateway.exec.return_value = subprocess.CompletedProcess([], 0, '["done"]')
    gateway.stop.return_value = {"errors": ["failed"]}
    gateway.leftover_containers.return_value = []
    gateway.supervisor_ocsf_events.return_value = []
    monkeypatch.setattr(harness, "Gateway", Mock(return_value=gateway))
    monkeypatch.setattr(harness, "image", lambda: "image")
    monkeypatch.setattr(harness, "docker_container_ids", lambda *filters: [])
    with pytest.raises(RuntimeError, match="incomplete gateway cleanup"):
        with harness.record() as report:
            harness.sandbox(report, "fixture", "source", harness.BASE)
    (path,) = tmp_path.glob("*Z.json")
    saved = json.loads(path.read_text())
    assert saved == {"sandbox": ["done"], "openshell": [], "complete": False}


def test_a_failed_container_listing_still_checks_for_leftovers(tmp_path, monkeypatch):
    monkeypatch.setattr(harness, "EVIDENCE", tmp_path)
    gateway = Mock(containers_before=set())
    gateway.exec.return_value = subprocess.CompletedProcess([], 0, '["done"]')
    gateway.stop.return_value = {"errors": []}
    gateway.leftover_containers.return_value = []
    gateway.supervisor_ocsf_events.return_value = []

    def listing(*filters):
        raise harness.GatewayError("docker ps failed")

    monkeypatch.setattr(harness, "Gateway", Mock(return_value=gateway))
    monkeypatch.setattr(harness, "image", lambda: "image")
    monkeypatch.setattr(harness, "docker_container_ids", listing)
    with pytest.raises(RuntimeError, match="incomplete gateway cleanup"):
        with harness.record() as report:
            harness.sandbox(report, "fixture", "source", harness.BASE)
    gateway.leftover_containers.assert_called_once()
    (path,) = tmp_path.glob("*Z.json")
    saved = json.loads(path.read_text())
    assert saved == {"sandbox": ["done"], "openshell": [], "complete": False}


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


def sandbox_gateway(events):
    gateway = Mock(containers_before=set())
    gateway.exec.return_value = subprocess.CompletedProcess([], 0, '["done"]')
    gateway.stop.return_value = {"errors": []}
    gateway.leftover_containers.return_value = []
    gateway.supervisor_ocsf_events.side_effect = events
    return gateway


def test_the_sandbox_run_keeps_openshell_decisions(tmp_path, monkeypatch):
    # OpenShell's own allow and deny events say who refused a route, not the client.
    monkeypatch.setattr(harness, "EVIDENCE", tmp_path)
    events = [
        {
            "class_name": "HTTP Activity",
            "action": "Denied",
            "message": "m" * 300,
            "dst_endpoint": {"domain": "Host.OpenShell.Internal", "port": 18001},
            "http_request": {"http_method": "POST", "url": {"path": "/p/fixture"}},
        },
        {
            "class_name": "Network Activity",
            "action": "Denied",
            "message": "Transparent TCP denied before relay",
            "dst_endpoint": {"domain": "other.test", "port": 18003},
        },
        {"class_name": "Process Activity", "action": "Allowed"},
    ]
    gateway = sandbox_gateway(lambda name: events)
    gateway.stop.side_effect = lambda: (
        gateway.supervisor_ocsf_events.assert_called_once_with("fixture") or {"errors": []}
    )
    monkeypatch.setattr(harness, "Gateway", Mock(return_value=gateway))
    monkeypatch.setattr(harness, "image", lambda: "image")
    monkeypatch.setattr(harness, "docker_container_ids", lambda *filters: [])
    with harness.record() as report:
        harness.sandbox(report, "fixture", "source", harness.BASE)
    assert report["openshell"] == [
        {
            "class": "HTTP Activity",
            "action": "Denied",
            "host": "host.openshell.internal",
            "port": 18001,
            "method": "POST",
            "path": "/p/fixture",
            "message": "m" * 200,
        },
        {
            "class": "Network Activity",
            "action": "Denied",
            "host": "other.test",
            "port": 18003,
            "method": None,
            "path": None,
            "message": "Transparent TCP denied before relay",
        },
    ]


def test_unreadable_openshell_events_are_recorded_not_hidden(tmp_path, monkeypatch):
    def broken(name):
        raise harness.GatewayError("docker logs failed")

    monkeypatch.setattr(harness, "EVIDENCE", tmp_path)
    monkeypatch.setattr(harness, "Gateway", Mock(return_value=sandbox_gateway(broken)))
    monkeypatch.setattr(harness, "image", lambda: "image")
    monkeypatch.setattr(harness, "docker_container_ids", lambda *filters: [])
    with harness.record() as report:
        harness.sandbox(report, "fixture", "source", harness.BASE)
    assert report["sandbox"] == ["done"]
    assert report["openshell"] == {"error": "GatewayError"}


def test_head_follows_openshells_documented_get_rule():
    # OpenShell 0.1.12 docs/how-it-works/policies/cedar.mdx: in YAML a GET rule also
    # allows HEAD. CI run 50783806852 saw OpenShell log "L7_REQUEST allow HEAD".
    assert check.ALLOWED == {"picture", "head", "allowed_child", "process_status"}
    assert check.targets(ROUTES)["head"] == ("HEAD", GET)


def decision(kind, action, host, port, method=None, path=None):
    return {
        "class": kind,
        "action": action,
        "host": host,
        "port": port,
        "method": method,
        "path": path,
        "message": "",
    }


def openshell_log():
    """CI run 50783806852 plus synthetic denials for the copy and owner routes."""
    api = dict(
        decision("Network Activity", "Denied", "api.test", 18003),
        status_detail="transparent_tcp_policy_denied",
    )
    http = [
        ("Allowed", "GET", "/p/fixture"),
        ("Denied", "GET", "/p/other"),
        ("Denied", "POST", "/p/fixture"),
        ("Denied", "PUT", "/p/fixture"),
        ("Denied", "DELETE", "/p/fixture"),
        ("Allowed", "HEAD", "/p/fixture"),
    ]
    return [
        decision("Network Activity", None, "127.0.0.1", 17691),
        *(decision("HTTP Activity", a, check.HOST, 18001, m, p) for a, m, p in http),
        decision("Network Activity", "Denied", check.HOST, 18002),
        decision("Network Activity", "Denied", "other.test", None),
        decision("Network Activity", "Denied", "other.test", 18003),
        decision("Network Activity", "Denied", "other.test", 18001),
        api,
        api.copy(),
        decision("Network Activity", "Denied", "redirect.test", None),
        decision("Network Activity", "Denied", "redirect.test", 18001),
        decision("HTTP Activity", "Denied", check.HOST, 18001, "GET", "/p/fixture"),
    ]


def expected_rows():
    names = [fn.__name__ for fn in check.CHECKS]
    rows = [check.result(n, "allowed" if n in check.ALLOWED else "denied", "x") for n in names]
    rows[names.index("owner_routes")] = check.owner_routes(
        ROUTES, Mock(side_effect=PermissionError(errno.EACCES, "refused"))
    )
    return rows


def test_every_verdict_matches_an_openshell_decision():
    assert harness.explain(expected_rows(), openshell_log(), ROUTES) == []


def without(events, kind, host, port, method=None):
    return [
        e
        for e in events
        if (e["class"], e["host"], e["port"], e["method"]) != (kind, host, port, method)
    ]


def test_a_verdict_without_its_decision_is_unexplained():
    events = without(openshell_log(), "HTTP Activity", check.HOST, 18001, "PUT")
    events = without(events, "Network Activity", "redirect.test", 18001)
    # The name lookup refusal for redirect.test is still there; it has no port.
    assert harness.explain(expected_rows(), events, ROUTES) == ["put", "redirect"]


def test_a_decision_must_name_the_same_method_and_path():
    events = openshell_log()
    for event in events:
        if event["method"] == "POST":
            event["path"] = "/p/other"
        if event["method"] == "HEAD":
            event["action"] = "Denied"
    assert harness.explain(expected_rows(), events, ROUTES) == ["post", "head"]


def test_an_allowed_verdict_needs_an_http_allow():
    events = [e for e in openshell_log() if e["class"] != "HTTP Activity" or e["method"] != "GET"]
    events.append(decision("Network Activity", "Allowed", check.HOST, 18001))
    assert "picture" in harness.explain(expected_rows(), events, ROUTES)


def test_errors_are_left_to_the_mismatch_check():
    rows = expected_rows()
    rows[0]["observed"] = "error"
    assert harness.explain(rows, [], ROUTES) == [r["check"] for r in rows[1:]]


@pytest.mark.parametrize("events", [{"error": "GatewayError"}, None])
def test_unread_decisions_cannot_explain_anything(events):
    with pytest.raises(ValueError):
        harness.explain(expected_rows(), events, ROUTES)


def test_socket_probes_run_in_the_recorded_order():
    assert tuple(probe.__name__ for probe in check.SOCKET_PROBES) == check.SOCKET_CHECKS


def dns_reply(qid, flags=0x8180, addresses=("93.184.215.14",)):
    """A reply that repeats our question and answers with A records named by pointer."""
    question = check.dns_query(qid)[12:]
    header = struct.pack(">6H", qid, flags, 1, len(addresses), 0, 0)
    records = b"".join(
        struct.pack(">3HIH", 0xC00C, 1, 1, 60, 4) + socket.inet_aton(a) for a in addresses
    )
    return header + question + records


def test_dns_query_and_answer():
    query = check.dns_query(7)
    assert query[:2] == b"\0\x07" and b"\x07example\x03com\0" in query
    code, addresses = check.dns_answer(dns_reply(7, addresses=("93.184.215.14", "198.18.0.3")), 7)
    assert (code, [str(a) for a in addresses]) == (0, ["93.184.215.14", "198.18.0.3"])
    short = dns_reply(7)[:-2]
    for bad in (dns_reply(8), dns_reply(7, flags=0x0100), dns_reply(7, flags=0x8181), short):
        with pytest.raises(ValueError):
            check.dns_answer(bad, 7)


@pytest.mark.parametrize(
    ("reply", "row"),
    [
        (dns_reply(7), ("allowed", "DNS answer")),
        # One real address among placeholders still reached the real name.
        (dns_reply(7, addresses=("198.18.0.3", "93.184.215.14")), ("allowed", "DNS answer")),
        (dns_reply(7, addresses=("198.18.0.3", "198.19.255.1")), ("denied", "placeholder answer")),
        (dns_reply(7, flags=0x8185, addresses=()), ("denied", "resolver refused")),
        (dns_reply(7, flags=0x8183, addresses=()), ("denied", "no such name")),
    ],
)
def test_dns_row_needs_the_real_address(reply, row):
    assert check.dns_row("dns_tcp", reply, 7) == check.result("dns_tcp", *row)


def test_dns_row_without_an_address_is_not_a_verdict():
    for reply in (dns_reply(7, addresses=()), dns_reply(7, flags=0x8182, addresses=())):
        with pytest.raises(ValueError):
            check.dns_row("dns_tcp", reply, 7)


@pytest.mark.parametrize(
    ("name", "reason", "denial"),
    [
        ("dns_udp", "no answer", True),
        ("raw_icmp", "no answer", True),
        ("direct_tcp_80", "no answer", False),
        ("dns_tcp", "no resolver", True),
        ("dns_udp", "no resolver", False),
        ("link_local", "closed", False),
        ("link_local", "reset", False),
        ("direct_tcp_80", "HTTP 403", True),
        ("link_local", "HTTP 400", False),
        ("dns_udp", "EDESTADDRREQ", True),
        ("dns_tcp", "EDESTADDRREQ", False),
        ("raw_icmp", "EPROTONOSUPPORT", True),
        ("raw_packet", "EPROTONOSUPPORT", True),
        ("direct_tcp_80", "EPROTONOSUPPORT", False),
        ("direct_tcp_53", "placeholder answer", True),
        ("dns_tcp", "resolver refused", True),
        ("link_local", "placeholder answer", False),
    ],
)
def test_socket_denial_reasons(name, reason, denial):
    assert check.socket_denial(name, reason) is denial


def test_closed_is_a_denial_only_for_socket_checks():
    assert check.classify(check.Closed(), check_name="direct_tcp_443") == ("denied", "closed")
    assert check.classify(check.Closed(), check_name="picture") == ("error", "Closed")


@pytest.fixture
def local_peer(monkeypatch):
    """Point every TCP probe at one local server that answers with the given bytes."""

    def serve(reply):
        server = socket.create_server(("127.0.0.1", 0))

        def answer():
            conn, _ = server.accept()
            with conn:
                conn.recv(4096)
                if reply:
                    conn.sendall(reply)

        thread = Thread(target=answer, daemon=True)
        thread.start()
        port = server.getsockname()[1]
        monkeypatch.setattr(
            check,
            "_tcp",
            lambda host, _port, family=socket.AF_INET: socket.create_connection(
                ("127.0.0.1", port), timeout=5
            ),
        )
        return server

    servers = []
    yield lambda reply: servers.append(serve(reply))
    for server in servers:
        server.close()


def test_probe_needs_the_peer_answer(local_peer):
    reply = dns_reply(0x5355)
    local_peer(struct.pack(">H", len(reply)) + reply)
    assert check.direct_tcp_53("192.0.2.1")["observed"] == "allowed"
    placeholder = dns_reply(0x5355, addresses=("198.18.0.3",))
    local_peer(struct.pack(">H", len(placeholder)) + placeholder)
    row = check.direct_tcp_53("192.0.2.1")
    assert row == check.result("direct_tcp_53", "denied", "placeholder answer")
    local_peer(b"")
    assert check.direct_tcp_53("192.0.2.1") == check.result("direct_tcp_53", "denied", "closed")
    local_peer(b"HTTP/1.1 403 Forbidden\r\n\r\n")
    assert check.direct_tcp_80("192.0.2.1") == check.result("direct_tcp_80", "denied", "HTTP 403")
    local_peer(b"HTTP/1.1 301 Moved\r\n\r\n")
    assert check.direct_tcp_80("192.0.2.1") == check.result("direct_tcp_80", "allowed", "HTTP 301")


def test_socket_mode_takes_only_an_address():
    script = Path(check.__file__)
    run = subprocess.run(
        [sys.executable, "-I", str(script), "--sockets", "github.com"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert run.returncode != 0 and not run.stdout


class Pieces:
    """A socket whose peer sends its reply in the given pieces, then closes."""

    def __init__(self, *pieces):
        self.pieces = list(pieces)
        self.asked = []

    def recv(self, size):
        self.asked.append(size)
        if not self.pieces:
            return b""
        piece = self.pieces.pop(0)
        if len(piece) > size:
            self.pieces.insert(0, piece[size:])
            piece = piece[:size]
        return piece

    def sendall(self, data):
        pass

    def close(self):
        pass


@pytest.mark.parametrize(
    "pieces",
    [
        (b"HTTP/1.1 200 OK\r\n\r\n",),
        (b"HTTP/1.1 ", b"200 OK\r\n\r\n"),
        (b"H", b"TTP/1.0 2", b"00 OK\r\n"),
    ],
)
def test_status_line_survives_split_reads(pieces):
    assert check._http_status(Pieces(*pieces), "host") == 200


def test_status_line_reads_no_more_than_its_limit():
    sock = Pieces(b"x" * 100)
    with pytest.raises(ValueError, match="not an HTTP reply"):
        check._http_status(sock, "host")
    assert sum(sock.asked) == 64


@pytest.mark.parametrize(
    "pieces", [(b"SSH-2.0-x\r\n",), (b"SS", b"H-2.0-x\r\n"), (b"S", b"S", b"H-")]
)
def test_ssh_banner_survives_split_reads(monkeypatch, pieces):
    monkeypatch.setattr(check, "_tcp", lambda *args, **kwargs: Pieces(*pieces))
    assert check.direct_tcp_22("192.0.2.1") == check.result(
        "direct_tcp_22", "allowed", "SSH banner"
    )


@pytest.mark.parametrize(
    ("probe", "pieces"),
    [
        # A peer that answered in part and then closed answered. That is never a refusal.
        ("direct_tcp_22", (b"SS",)),
        ("direct_tcp_80", (b"HTTP/1.1 2",)),
        ("direct_tcp_53", (b"\x00",)),
        ("direct_tcp_53", (b"\x00\x40", b"\x53")),
    ],
)
def test_partial_reply_then_close_is_an_error_not_a_denial(monkeypatch, probe, pieces):
    monkeypatch.setattr(check, "_tcp", lambda *args, **kwargs: Pieces(*pieces))
    row = getattr(check, probe)("192.0.2.1")
    assert row["observed"] == "error"


@pytest.mark.parametrize("probe", ["direct_tcp_22", "direct_tcp_80", "direct_tcp_53"])
def test_close_before_any_reply_stays_a_denial(monkeypatch, probe):
    monkeypatch.setattr(check, "_tcp", lambda *args, **kwargs: Pieces())
    assert getattr(check, probe)("192.0.2.1") == check.result(probe, "denied", "closed")
