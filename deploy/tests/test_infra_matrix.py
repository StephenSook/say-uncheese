"""Exercise the worker checks with no gateway, containers or listening sockets."""

import hashlib
import json
import subprocess
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import pytest

from services.broker.takeback import Readback
from services.guard.gen import sandbox_pb2 as sb

ROOT = Path(__file__).resolve().parents[2]
POLICY = ROOT / "policy/helper.base.yaml"
MANIFEST = ROOT / "services/guard/manifest.toml"
PIN = dict(line.split("=") for line in (ROOT / "versions.lock").read_text().splitlines())[
    "openshell"
]
BASE = ["pins", "gateway", "policy", "control_dir", "write_outside", "write_inside"]


def result(code=0, text=""):
    return subprocess.CompletedProcess([], code, text, "")


class FakeGateway:
    cli = Path("/prefix/bin/openshell")

    def __init__(self, fault):
        self.fault = fault
        self.stopped = False
        self.name = None
        self.writes = {}

    def start(self):
        if self.fault == "start":
            raise RuntimeError("startup failed")

    def tail_log(self, n=20):
        assert not self.name
        (entry,) = tomllib.loads(MANIFEST.read_text())["openshell"]["gateway"]["interceptors"]
        count = len(entry["bindings"]) + (self.fault == "count")
        name = "different" if self.fault == "name" else entry["name"]
        stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        return (
            f"{stamp}  INFO openshell_gateway_interceptors::plan: "
            f"gateway interceptors initialized bindings={count} profile_sources=0\n"
            f"{stamp}  INFO openshell_gateway_interceptors::runtime: "
            f"gateway interceptor evaluated interceptor={name} binding_id=validate-UpdateConfig\n"
        )

    def guard_alive(self):
        return self.fault != "dead"

    def create_sandbox(self, name, image, policy):
        assert image and policy == POLICY
        if self.fault == "create":
            raise RuntimeError("not ready")
        self.name = name

    def effective(self, name):
        assert name == self.name
        if self.fault == "readback":
            raise RuntimeError("unavailable")
        policy = sb.SandboxPolicy()
        policy.landlock.compatibility = (
            "best_effort" if self.fault == "weak" else "hard_requirement"
        )
        return Readback(1, policy, "not admitted" if self.fault == "rejected" else None)

    def exec(self, name, *cmd):
        assert name == self.name
        if cmd == ("stat", "-c", "%a", "/var/tmp"):
            return result(0, "755\n" if self.fault == "mode" else "1777\n")
        if cmd[0] == "cat":
            return result(0, "different" if self.fault == "bytes" else self.writes[cmd[1]])
        assert cmd[:3] == ("python3", "-B", "-c")
        path = cmd[4]
        assert Path(path).parent in {Path("/var/tmp"), Path("/sandbox")}
        if "lstat" in cmd[3]:
            if self.fault == "no_stat":
                return result(1)
            return result(0, "present\n" if path in self.writes else "absent\n")
        assert "write" in cmd[3]
        if path.startswith("/var/tmp/"):
            if self.fault == "transport":
                return result(1)
            if self.fault in {"outside", "left_file"}:
                self.writes[path] = cmd[5]
            return result() if self.fault == "outside" else result(1, "denied\n")
        if self.fault == "inside":
            return result(1)
        self.writes[path] = cmd[5]
        return result()

    def stop(self):
        self.stopped = True
        return {
            "errors": ["stop"] if self.fault == "stop" else [],
            "sandboxes_deleted": [self.name] if self.name and self.fault != "delete" else [],
            "gateway_exit": -15,
            "guard_exit": -15,
        }

    def leftover_containers(self):
        assert self.stopped
        return ["extra"] if self.fault == "container" else []


def run_matrix(tmp_path, monkeypatch, fault="", guarded=True):
    from eval import infra_matrix as matrix

    gw = FakeGateway(fault)
    factory = Mock(return_value=gw)
    monkeypatch.setattr(matrix, "Gateway", factory)
    monkeypatch.setattr(matrix, "GatewayPolicies", lambda gateway: gateway)
    lsm = tmp_path / "lsm"
    if fault != "missing":
        lsm.write_text("lockdown,nolandlock" if fault == "lsm" else "lockdown,landlock,yama\n")
    monkeypatch.setattr(matrix, "LSM", lsm)

    def command(args, **kwargs):
        if args == [str(gw.cli), "--version"]:
            return result(0, f"openshell {PIN}" + (".1" if fault == "pin" else ""))
        if args == ["docker", "--version"]:
            return result(int(fault == "docker"), "Docker fixture")
        if args == ["uname", "-r"]:
            return result(0, "kernel fixture")
        assert args[:2] == ["docker", "build"] and args[-1] == str(ROOT / "sandbox")
        return result(int(fault == "build"), "image")

    monkeypatch.setattr(matrix.subprocess, "run", command)
    out = tmp_path / "out"
    code = matrix.main(["--out", str(out)] + (["--with-guard"] if guarded else []))
    report = json.loads((out / "summary.json").read_text())
    assert (factory.call_args.kwargs.get("guard_ledger") is not None) == guarded
    assert gw.stopped
    assert report["with_guard"] is guarded
    assert list(report["rows"]) == BASE + (["bindings"] if guarded else []) + ["cleanup"]
    return code, report


@pytest.mark.parametrize("guarded", [False, True])
def test_matrix_passes(tmp_path, monkeypatch, guarded):
    code, report = run_matrix(tmp_path, monkeypatch, guarded=guarded)
    assert code == 0, report
    assert report["counts"] == {"PASS": len(report["rows"]), "FAIL": 0}
    assert all(row["status"] == "PASS" and row["evidence"] for row in report["rows"].values())
    assert report["versions"]["kernel"] == "kernel fixture"
    assert report["versions"]["docker"] == "Docker fixture"


@pytest.mark.parametrize(
    ("fault", "row"),
    [
        ("lsm", "pins"),
        ("missing", "pins"),
        ("pin", "pins"),
        ("docker", "pins"),
        ("start", "gateway"),
        ("build", "policy"),
        ("create", "policy"),
        ("weak", "policy"),
        ("rejected", "policy"),
        ("readback", "policy"),
        ("mode", "control_dir"),
        ("outside", "write_outside"),
        ("left_file", "write_outside"),
        ("transport", "write_outside"),
        ("no_stat", "write_outside"),
        ("inside", "write_inside"),
        ("bytes", "write_inside"),
        ("count", "bindings"),
        ("name", "bindings"),
        ("dead", "bindings"),
        ("container", "cleanup"),
        ("delete", "cleanup"),
        ("stop", "cleanup"),
    ],
)
def test_matrix_fails_closed(tmp_path, monkeypatch, fault, row):
    code, report = run_matrix(tmp_path, monkeypatch, fault)
    assert code == 1 and report["counts"]["FAIL"] > 0
    failed = report["rows"][row]
    assert failed["status"] == "FAIL" and failed["evidence"]
    if fault == "readback":
        assert "CANNOT VERIFY" in str(failed)
        assert hashlib.sha256(POLICY.read_bytes()).hexdigest() in str(failed)
    if fault in {"outside", "left_file", "transport", "no_stat"}:
        assert report["rows"]["write_inside"]["status"] == "PASS"


def test_missing_row_is_failure(tmp_path, monkeypatch):
    from eval import infra_matrix as matrix

    original = matrix.summarize

    def drop(rows, *args):
        del rows["bindings"]
        return original(rows, *args)

    monkeypatch.setattr(matrix, "summarize", drop)
    code, report = run_matrix(tmp_path, monkeypatch)
    assert code == 1 and report["counts"]["FAIL"] == 1
    assert report["rows"]["bindings"]["status"] == "FAIL"
