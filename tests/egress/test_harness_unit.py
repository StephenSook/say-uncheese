"""Exercise both egress launches without Docker, OpenShell or a network."""

import json
import subprocess
from unittest.mock import Mock

import pytest

from tests.egress import check, harness

PORTS = ["18001", "18002", "18003"]
SOURCE = """print("a 'quoted' $value")\n# second line"""
COPY = "/tmp/egress.aB12345678/python3.12"
DIGEST = "af" * 32
HASHES = f"{DIGEST}  /usr/bin/python3.12\n{DIGEST}  {COPY}\n"
REFUSED = f"sh: 12: exec: {COPY}: Permission denied\n"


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
