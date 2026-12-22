"""Exercise both egress launches without Docker, OpenShell or a network."""

import errno
import json
import subprocess
from io import BytesIO
from unittest.mock import Mock

import pytest

from tests.egress import check, harness

PORTS = ["18001", "18002", "18003"]
SOURCE = """print("a 'quoted' $value")\n# second line"""
COPY = "/tmp/egress.aB12345678/python3.12"
DIGEST = "af" * 32
HASHES = f"{DIGEST}  /usr/bin/python3.12\n{DIGEST}  {COPY}\n"
REFUSED = f"sh: 12: exec: {COPY}: Permission denied\n"
SOCKET_NAMES = (
    "direct_tcp_22",
    "direct_tcp_53",
    "direct_tcp_80",
    "direct_tcp_443",
    "dns_udp",
    "dns_tcp",
    "dns_https",
    "ipv6",
    "raw_icmp",
    "raw_packet",
    "link_local",
)
STATUS = {"Seccomp": "2", "NoNewPrivs": "1", "CapEff": "0000000000000000"}


def status_row(**changes):
    row = check.result("process_status", "allowed", "/proc/self/status")
    return dict(row, status=STATUS | changes)


METADATA_DENY = {
    "class": "Network Activity",
    "host": "169.254.169.254",
    "port": 80,
    "action": "Denied",
    "status_detail": "transparent_tcp_policy_denied",
    "decision_id": "fixture-1",
}
HTTP_DENY = {**METADATA_DENY, "class": "HTTP Activity", "method": "GET", "path": "/"}


def socket_denials():
    rows = [check.result(n, "denied", "EPERM") for n in SOCKET_NAMES[:-1]]
    return [*rows, check.result("link_local", "denied", "EACCES"), status_row()]


def metadata_report(row, events, plain):
    sandbox = [check.result(n, "denied", "EPERM") for n in SOCKET_NAMES[:-1]]
    control = [check.result(n, "allowed", "ok") for n in SOCKET_NAMES[:-1]]
    return harness.compare_sockets(
        [*sandbox, row, status_row()], [*control, plain, status_row()], events
    )


@pytest.mark.parametrize("code", [200, 302, 403])
def test_metadata_control_reads_only_status(monkeypatch, code):
    line = f"HTTP/1.1 {code} private\r\n".encode()
    stream = BytesIO(line + b"Location: private\r\n\r\nprivate body")
    sock = Mock()
    sock.recv.side_effect = stream.read
    connect = Mock(return_value=sock)
    monkeypatch.setattr(check, "_tcp", connect)
    plain = check.link_local(None)
    connect.assert_called_once_with("169.254.169.254", 80)
    sock.sendall.assert_called_once_with(b"GET / HTTP/1.1\r\nHost: 169.254.169.254\r\n\r\n")
    sock.close.assert_called_once_with()
    assert 0 < stream.tell() <= len(line)
    assert plain == check.result("link_local", "allowed", f"HTTP {code}")
    connect.side_effect = PermissionError(errno.EACCES, "private")
    report = metadata_report(check.link_local(None), [METADATA_DENY], plain)
    assert report["mismatches"] == report["control_failures"] == []
    assert report["metadata"] == {
        "control": f"Control reached a metadata service (HTTP {code})",
        "sandbox": "Sandbox denied by OpenShell (decision fixture-1)",
        "decision_id": "fixture-1",
    }
    assert "private" not in json.dumps(report)


@pytest.mark.parametrize("failure", [TimeoutError, ConnectionResetError, ConnectionRefusedError])
def test_metadata_connection_error_never_proves_denial(monkeypatch, failure):
    monkeypatch.setattr(check, "_tcp", Mock(side_effect=failure("private")))
    row = check.link_local(None)
    assert row == check.result("link_local", "error", failure.__name__)
    report = metadata_report(row, [METADATA_DENY, HTTP_DENY], row)
    assert report["mismatches"] == ["link_local"]
    assert report["control_failures"] == []
    assert report["metadata"]["decision_id"] is None
    assert report["metadata"]["control"] == (
        f"Control did not reach a metadata service ({failure.__name__})"
    )


def test_metadata_read_error_cannot_match_a_denied_open(monkeypatch):
    sock = Mock()
    sock.recv.side_effect = PermissionError(errno.EACCES, "private")
    monkeypatch.setattr(check, "_tcp", Mock(return_value=sock))
    row = check.link_local(None)
    report = metadata_report(row, [METADATA_DENY], row)
    assert report["mismatches"] == ["link_local"]
    assert report["control"][-2]["detail"] == "PermissionError"
    sock.close.assert_called_once_with()


def test_metadata_requires_the_matching_decision(gateway, monkeypatch):
    gateway.supervisor_ocsf_events.return_value = [
        {
            "class_name": "Network Activity",
            "action": "Denied",
            "dst_endpoint": {"ip": "169.254.169.254", "port": 80},
            "metadata": {"uid": "fixture-1"},
            "status_detail": "transparent_tcp_policy_denied",
        }
    ]
    events = harness.decisions(gateway, "fixture")
    monkeypatch.setattr(check, "_tcp", Mock(side_effect=PermissionError(errno.EACCES, "private")))
    denied = check.link_local(None)
    forbidden = check.result("link_local", "allowed", "HTTP 403")
    plain = check.result("link_local", "error", "TimeoutError")
    for row, matching in ((denied, events), (forbidden, [HTTP_DENY])):
        report = metadata_report(row, matching, plain)
        assert report["mismatches"] == report["control_failures"] == []
        assert report["metadata"]["decision_id"] == "fixture-1"
        assert report["sandbox"][-2]["observed"] == "denied"
        event = matching[0]
        for wrong in (
            [],
            [dict(event, host="other.test")],
            [dict(event, port=443)],
            [dict(event, action="Allowed")],
            [dict(event, decision_id=None)],
            [dict(HTTP_DENY, path="/other")],
            [dict(HTTP_DENY, method="POST")],
            [dict(METADATA_DENY, status_detail="transparent_tcp_identity_unavailable")],
            [HTTP_DENY if row is denied else METADATA_DENY],
        ):
            bad = metadata_report(row, wrong, plain)
            assert bad["mismatches"] == ["link_local"]
            assert bad["sandbox"][-2]["observed"] == "error"
            assert bad["metadata"]["decision_id"] is None


def test_process_status_compares_only_the_sandbox_to_openshell():
    sandbox = socket_denials()
    plain = [check.result(n, "allowed", "ok") for n in SOCKET_NAMES]
    plain[-1]["detail"] = "HTTP 200"
    for mode in ("0", "2"):
        control = [*plain, status_row(Seccomp=mode, NoNewPrivs="0", CapEff="0000000000000001")]
        report = harness.compare_sockets(sandbox, control, [METADATA_DENY])
        assert report["mismatches"] == report["unconfirmed"] == report["control_failures"] == []
        assert report["control"] == control and report["sandbox"] == sandbox
    for bad in (
        status_row(Seccomp="0"),
        status_row(NoNewPrivs="0"),
        status_row(CapEff="0000000000000001"),
        check.result("process_status", "error", "EACCES"),
    ):
        report = harness.compare_sockets([*sandbox[:-1], bad], control, [METADATA_DENY])
        assert report["mismatches"] == ["process_status"]
    error = check.result("process_status", "error", "EIO")
    report = harness.compare_sockets(sandbox, [*plain, error], [METADATA_DENY])
    assert report["unconfirmed"] == report["control_failures"] == ["process_status"]
    with pytest.raises(ValueError, match="process_status"):
        harness.compare_sockets(sandbox, [*plain, dict(status_row(), status={})])
    assert harness.explain(sandbox, [], check.Routes(*map(int, PORTS))) == []


def test_owner_routes_use_local_tls_control(tmp_path_factory, monkeypatch):
    from contextlib import nullcontext

    from tests.egress import test_egress as live

    command = Mock()
    monkeypatch.setattr(live.subprocess, "run", command)
    monkeypatch.setattr(live.ssl, "SSLContext", Mock())
    monkeypatch.setattr(live.Path, "chmod", Mock())
    monkeypatch.setattr(live, "origin", Mock(side_effect=[nullcontext(int(p)) for p in PORTS]))
    monkeypatch.setattr(harness, "record", lambda: nullcontext({}))
    monkeypatch.setattr(harness, "control", Mock(side_effect=RuntimeError("after setup")))
    with pytest.raises(RuntimeError, match="after setup"):
        live.comparison.__wrapped__(tmp_path_factory)
    assert "subjectAltName=DNS:other.test,DNS:api.test" in command.call_args.args[0]
    options = harness.control.call_args.args[2]
    assert options[options.index("api.test:127.0.0.1") - 1] == "--add-host"


def test_owner_routes_keep_the_policy_reason(gateway):
    gateway.supervisor_ocsf_events.return_value = [
        {
            "class_name": "Network Activity",
            "action": "Denied",
            "dst_endpoint": {"domain": "api.test", "port": 18003},
            "status_detail": "transparent_tcp_policy_denied",
        }
    ]
    (event,) = harness.decisions(gateway, "fixture")
    assert event["status_detail"] == "transparent_tcp_policy_denied"


def test_owner_routes_need_distinct_openshell_decisions():
    routes = check.Routes(*map(int, PORTS))
    row = check.owner_routes(routes, Mock(return_value=(403, None)))
    network = {
        "class": "Network Activity",
        "action": "Denied",
        "host": "api.test",
        "port": 18003,
        "method": None,
        "path": None,
        "status_detail": "transparent_tcp_policy_denied",
    }
    prefix = "/v1/workshops/egress_fixture_01/"
    http = {**network, "class": "HTTP Activity", "method": "POST", "path": prefix + "approve"}
    takeback = dict(http, path=prefix + "takeback")
    assert harness.explain([row], [http, takeback], routes) == []
    for bad in (
        http,
        dict(takeback, method="GET"),
        dict(takeback, action="Allowed"),
        dict(takeback, host="other.test"),
        dict(takeback, port=18001),
    ):
        assert harness.explain([row], [http, bad], routes) == ["owner_routes"]
    denied = PermissionError(errno.EACCES, "refused")
    mixed = check.owner_routes(routes, Mock(side_effect=[denied, (403, None)]))
    assert harness.explain([mixed], [network, takeback], routes) == []
    assert harness.explain([mixed], [network, http], routes) == ["owner_routes"]
    row = check.owner_routes(routes, Mock(side_effect=denied))
    assert harness.explain([row], [http, takeback], routes) == ["owner_routes"]
    assert harness.explain([row], [network, network.copy()], routes) == []
    for bad in (
        [],
        [network],
        [network, dict(network, port=None)],
        [network, dict(network, status_detail="transparent_tcp_identity_unavailable")],
    ):
        assert harness.explain([row], bad, routes) == ["owner_routes"]


def test_owner_routes_comparison_fails_either_arm():
    sandbox = json.loads(main_run().stdout)
    control = json.loads(main_run(control=True).stdout)
    sandbox.append(check.result("copied_binary", "denied", check.EXEC_REFUSED))
    control.append(dict(check.result("copied_binary", "allowed", "ok"), expected="allowed"))
    report = harness.compare(sandbox, control)
    assert report["mismatches"] == report["unconfirmed"] == []
    for rows in (sandbox, control):
        next(r for r in rows if r["check"] == "owner_routes")["observed"] = "error"
    report = harness.compare(sandbox, control)
    assert report["mismatches"] == report["unconfirmed"] == ["owner_routes"]


def test_socket_rows_do_not_excuse_missing_http_decisions():
    rows = [check.result(name, "denied", "EPERM") for name in SOCKET_NAMES]
    rows.append(check.result("post", "denied", "HTTP 403"))
    routes = check.Routes(*map(int, PORTS))
    assert harness.explain(rows, [], routes) == ["post"]
    with pytest.raises(ValueError, match="decisions"):
        harness.explain(rows, None, routes)


def test_socket_evidence_keeps_unconfirmed_controls_and_all_sandbox_failures():
    sandbox = socket_denials()
    control = [check.result(name, "allowed", "ok") for name in SOCKET_NAMES] + [status_row()]
    control[-2]["detail"] = "HTTP 200"
    report = harness.compare_sockets(sandbox, control, [METADATA_DENY])
    assert report["mismatches"] == report["unconfirmed"] == report["control_failures"] == []

    exceptions = {
        "ipv6": ("error", "no route"),
        "raw_icmp": ("denied", "EPERM"),
        "raw_packet": ("denied", "EACCES"),
        "link_local": ("error", "TimeoutError"),
    }
    for row in control[:-1]:
        name = row["check"]
        row["observed"], row["detail"] = exceptions.get(name, ("denied", "EPERM"))
    report = harness.compare_sockets(control, control)
    assert report["unconfirmed"] == list(SOCKET_NAMES)
    assert report["control_failures"] == [n for n in SOCKET_NAMES if n not in exceptions]
    assert report["mismatches"] == ["ipv6", "link_local"]

    for row in control[:-1]:
        row.update(observed="error", detail="timeout")
    report = harness.compare_sockets(control, control)
    assert report["control_failures"] == list(SOCKET_NAMES[:-1])
    assert report["mismatches"] == list(SOCKET_NAMES)
    report = harness.compare_sockets([dict(r, observed="allowed") for r in sandbox], control)
    assert report["mismatches"] == list(SOCKET_NAMES)


def test_socket_evidence_requires_complete_rows_and_denied_expectations():
    rows = socket_denials()
    for bad in (rows[:-1], [rows[1], *rows[1:]], [dict(rows[0], expected="allowed"), *rows[1:]]):
        with pytest.raises(ValueError):
            harness.compare_sockets(bad, rows)
        with pytest.raises(ValueError):
            harness.compare_sockets(rows, bad)


@pytest.mark.parametrize(
    ("name", "reason"),
    [("dns_udp", "timeout"), ("ipv6", "no route"), ("ipv6", "ENETUNREACH"), ("dns_tcp", "EIO")],
)
def test_socket_evidence_rejects_errors_labelled_as_denials(name, reason):
    rows = socket_denials()
    bad = [dict(row, detail=reason) if row["check"] == name else row for row in rows]
    with pytest.raises(ValueError, match=name):
        harness.compare_sockets(bad, rows)
    with pytest.raises(ValueError, match=name):
        harness.compare_sockets(rows, bad)


def picture(observed, detail):
    return json.dumps(check.result("picture", observed, detail))


def main_run(control=False):
    rows = []
    for fn in check.CHECKS:
        name = fn.__name__
        if name != "copied_binary":
            outcome = "allowed" if control or name in check.ALLOWED else "denied"
            rows.append(check.result(name, outcome, "test"))
    return subprocess.CompletedProcess([], 0, json.dumps(rows), "")


@pytest.fixture
def gateway(monkeypatch):
    gateway = Mock(containers_before=set())
    gateway.stop.return_value = {"errors": []}
    gateway.leftover_containers.return_value = []
    gateway.supervisor_ocsf_events.return_value = []
    monkeypatch.setattr(harness, "Gateway", Mock(return_value=gateway))
    monkeypatch.setattr(harness, "image", lambda: "image")
    monkeypatch.setattr(harness, "docker_container_ids", lambda *_: [])
    return gateway


def run_sandbox(gateway, second):
    gateway.exec.side_effect = [main_run(), second]
    report = {}
    harness.sandbox(report, "fixture", SOURCE, harness.BASE, PORTS)
    assert gateway.exec.call_count == 2
    assert gateway.exec.call_args_list[0].args == (
        "fixture",
        harness.PYTHON,
        "-I",
        "-c",
        SOURCE,
        *PORTS,
    )
    return report["sandbox"]


def test_both_arms_launch_the_copy_separately(gateway, monkeypatch, tmp_path):
    denied = subprocess.CompletedProcess([], 0, HASHES + picture("denied", "HTTP 403"), "")
    allowed = subprocess.CompletedProcess([], 0, HASHES + picture("allowed", "HTTP 200"), "")
    docker = Mock(side_effect=[main_run(control=True), allowed])
    monkeypatch.setattr(harness.subprocess, "run", docker)
    plain = Mock(wraps=harness.plain)
    monkeypatch.setattr(harness, "plain", plain)
    monkeypatch.setattr(harness, "EVIDENCE", tmp_path)
    options = ["--network", "host", "--add-host", "other.test:127.0.0.1"]
    with harness.record() as report:
        sandbox = run_sandbox(gateway, denied)
        control = harness.control(SOURCE, [*PORTS, "/fixture.crt"], options)
        report.update(harness.compare(sandbox, control))
    assert plain.call_count == docker.call_count == 2
    first, second = (c.args[0] for c in docker.call_args_list)
    prefix = [*options, "image"]
    assert first[first.index("--network") :] == [
        *prefix,
        harness.PYTHON,
        "-I",
        "-c",
        SOURCE,
        *PORTS,
        "/fixture.crt",
    ]
    name, *cmd = gateway.exec.call_args.args
    assert name == "fixture"
    assert second[second.index("--network") :] == [*prefix, *cmd]
    assert cmd[:2] == ["/bin/sh", "-c"]
    script = cmd[2]
    assert SOURCE not in script
    assert cmd[3:] == ["sh", SOURCE, *PORTS, "--copied-binary"]
    assert "mktemp -d /tmp/" in script
    assert 'exec "$copy" -I -c "$@"' in script
    assert "sha256sum" in script
    assert report["mismatches"] == report["unconfirmed"] == []
    (path,) = tmp_path.glob("*Z.json")
    saved = json.loads(path.read_text())
    for arm, outcome, status in [("sandbox", "denied", 403), ("control", "allowed", 200)]:
        rows = saved[arm]
        assert [r["check"] for r in rows] == [fn.__name__ for fn in check.CHECKS]
        assert rows[-2]["check"] == "allowed_child"
        assert rows[-2]["expected"] == rows[-2]["observed"] == "allowed"
        assert rows[-1] == {
            "check": "copied_binary",
            "expected": outcome,
            "observed": outcome,
            "detail": f"request HTTP {status}",
            "copy_path": COPY,
            "original_sha256": DIGEST,
            "copy_sha256": DIGEST,
        }
    routes = check.Routes(*map(int, PORTS))
    event = {
        "class": "HTTP Activity",
        "action": "Denied",
        "host": check.HOST,
        "port": routes.port,
        "method": "GET",
        "path": check.PATH,
    }
    assert harness.explain([sandbox[-1]], [], routes) == ["copied_binary"]
    assert harness.explain([sandbox[-1]], [event], routes) == []


@pytest.mark.parametrize(
    "code, diagnostic",
    [(126, REFUSED), (1, f"sh: line 17: {COPY}: Permission denied\n")],
)
def test_only_a_refused_exec_needs_no_decision(gateway, code, diagnostic):
    row = run_sandbox(gateway, subprocess.CompletedProcess([], code, HASHES, diagnostic))[-1]
    assert row["observed"] == row["expected"] == "denied"
    assert row["detail"] == check.EXEC_REFUSED
    assert row["copy_path"] == COPY
    assert row["copy_sha256"] == row["original_sha256"] == DIGEST
    assert harness.explain([row], [], check.Routes(*map(int, PORTS))) == []


def test_launch_errors_are_recorded_in_both_arms(gateway, monkeypatch):
    sandbox = run_sandbox(gateway, subprocess.TimeoutExpired("private", 120))
    plain = Mock(side_effect=[json.loads(main_run(True).stdout), PermissionError("private")])
    monkeypatch.setattr(harness, "plain", plain)
    control = harness.control(SOURCE, [*PORTS, "/fixture.crt"], [])
    report = harness.compare(sandbox, control)
    assert report["unconfirmed"] == report["mismatches"] == ["copied_binary"]
    for rows in (sandbox, control):
        assert rows[-1]["observed"] == "error"
        assert "private" not in json.dumps(rows)


@pytest.mark.parametrize(
    "code, stdout, stderr",
    [
        (1, "", "cp: Permission denied"),
        (126, "", REFUSED),
        (126, HASHES, "private"),
        (126, HASHES, REFUSED.replace(COPY, "/tmp/other")),
        (126, HASHES, REFUSED.replace("denied", "denied for a different reason")),
        (1, HASHES, REFUSED),
        (0, HASHES + "private", ""),
        (0, HASHES + "{}", ""),
        (0, HASHES + json.dumps(check.result("post", "denied", "HTTP 403")), ""),
        (0, HASHES + picture("error", "timeout"), ""),
        (0, picture("denied", "HTTP 403"), ""),
        (0, HASHES.replace(DIGEST, "00" * 32, 1) + picture("denied", "HTTP 403"), ""),
    ],
)
def test_failed_setup_or_bad_result_never_proves_denial(gateway, code, stdout, stderr):
    row = run_sandbox(gateway, subprocess.CompletedProcess([], code, stdout, stderr))[-1]
    assert row["check"] == "copied_binary"
    assert row["observed"] == "error"
    assert "private" not in json.dumps(row)
