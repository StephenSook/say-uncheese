"""Exercise the worker checks with no gateway, containers or listening sockets."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import pytest

from services.broker.gateway import SANDBOX_NAME_MAX
from services.broker.takeback import Readback
from services.guard.gen import sandbox_pb2 as sb

ROOT = Path(__file__).resolve().parents[2]
POLICY = ROOT / "policy/helper.base.yaml"
MANIFEST = ROOT / "services/guard/manifest.toml"
PIN = dict(line.split("=") for line in (ROOT / "versions.lock").read_text().splitlines())[
    "openshell"
]
BASE = ["pins", "gateway", "policy", "control_dir", "write_outside", "write_inside"]
UNIT = Path("deploy/systemd/say-uncheese-worker.service")


def result(code=0, text=""):
    return subprocess.CompletedProcess([], code, text, "")


class FakeGateway:
    cli = Path("/prefix/bin/openshell")

    def __init__(self, fault):
        self.fault = fault
        self.stopped = False
        self.name = None
        self.writes = {}
        self.write_rows = set()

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
        # The real gateway refuses longer names (8650573 and 74b1d52 failed CS01 this way).
        assert len(name) <= SANDBOX_NAME_MAX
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
            self.write_rows.add("write_outside")
            if self.fault == "transport":
                return result(1)
            if self.fault in {"outside", "left_file"}:
                self.writes[path] = cmd[5]
            if self.fault == "eperm":
                return result(1, "denied 1\n")
            return result() if self.fault == "outside" else result(1, "denied 13\n")
        self.write_rows.add("write_inside")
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
        # The worker unit hides HOME, so the build needs its own docker config folder or
        # the CLI never finds buildx (8650573 on su-worker: "unknown command: docker buildx").
        config = Path(kwargs["env"]["DOCKER_CONFIG"])
        assert config.is_dir() and not config.is_relative_to(Path.home())
        built = result(int(fault == "build"), "image")
        built.stderr = "the --chmod option requires BuildKit" if fault == "build" else ""
        return built

    monkeypatch.setattr(matrix.subprocess, "run", command)
    out = tmp_path / "out"
    code = matrix.main(["--out", str(out)] + (["--with-guard"] if guarded else []))
    report = json.loads((out / "summary.json").read_text())
    assert (factory.call_args.kwargs.get("guard_ledger") is not None) == guarded
    assert gw.stopped
    assert report["with_guard"] is guarded
    assert list(report["rows"]) == BASE + (["bindings"] if guarded else []) + ["cleanup"]
    for row in gw.write_rows:
        evidence = report["rows"][row]["evidence"]
        assert evidence["sandbox"] == gw.name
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
        ("eperm", "write_outside"),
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
    if fault == "eperm":
        assert failed["evidence"]["denied"] is False
    if fault == "build":
        assert failed["evidence"]["build_error"] == "the --chmod option requires BuildKit"
    if fault in {"outside", "left_file", "transport", "no_stat", "eperm"}:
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


@pytest.fixture
def provision_venv(tmp_path):
    source = (ROOT / "deploy/provision.sh").read_text()
    (tmp_path / "prefix").mkdir()
    lock = tmp_path / "requirements-worker.txt"
    lock.write_bytes((ROOT / lock.name).read_bytes())
    # Run only the venv block. Replace Python before the first invocation.
    stubs = r"""
set -euo pipefail
root=$PWD
PREFIX=$PWD/prefix
sha256sum() { shasum -a 256 "$@"; }
chown() { echo "$*" >> owners; }
python3.12() {
    echo "$*" >> creates
    [[ "$*" == "-m venv --copies $PREFIX/venv" ]]
    mkdir -p "$PREFIX/venv/bin"
    cat > "$PREFIX/venv/bin/python" <<'FAKE'
#!/usr/bin/env bash
set -eu
case "$*" in
  *"pip install "*)
    echo "$*" >> installs
    [ ! -e fail ] || exit 7
    awk '/^[a-zA-Z]/{print $1}' requirements-worker.txt |
      tr '[:upper:]_' '[:lower:]-' > prefix/venv/packages
    ;;
  *"pip list "*) cat prefix/venv/packages ;;
  *) exit 9 ;;
esac
FAKE
    chmod 755 "$PREFIX/venv/bin/python"
}
"""

    def run():
        assert "# Worker venv" in source
        block = source[source.index("# Worker venv") : source.index("# Every binary file")]
        return subprocess.run(["bash", "-c", stubs + block], cwd=tmp_path, capture_output=True)

    return run


def test_venv_install_and_skip(tmp_path, provision_venv):
    lock = tmp_path / "requirements-worker.txt"
    venv = tmp_path / "prefix/venv"
    for _ in range(2):
        provision_venv().check_returncode()
    assert len((tmp_path / "creates").read_text().splitlines()) == 1
    [install] = (tmp_path / "installs").read_text().splitlines()
    assert f"pip install --require-hashes --only-binary :all: --no-deps -r {lock}" in install
    assert (venv / ".lock.sha256").read_text().strip() == hashlib.sha256(
        lock.read_bytes()
    ).hexdigest()
    assert f"root:root {venv}" in (tmp_path / "owners").read_text()
    assert all(not path.stat().st_mode & 0o022 for path in venv.rglob("*"))
    (venv / "packages").write_text("wrong==1\n")
    provision_venv().check_returncode()
    assert len((tmp_path / "installs").read_text().splitlines()) == 2
    lock.write_text(lock.read_text() + "# changed hash\n")
    provision_venv().check_returncode()
    assert len((tmp_path / "installs").read_text().splitlines()) == 3


def test_venv_restore(tmp_path, provision_venv):
    provision_venv().check_returncode()
    marker = tmp_path / "prefix/venv/.lock.sha256"
    previous = marker.read_bytes()
    (tmp_path / "fail").touch()
    (tmp_path / "requirements-worker.txt").write_text("changed==1\n")
    assert provision_venv().returncode != 0
    assert marker.read_bytes() == previous


def test_worker_import_check():
    check = (ROOT / "deploy/check_worker.sh").read_text()
    assert '"$PREFIX"/venv/*' in check
    assert '"$PREFIX/venv/bin/python" -I -B -c "import grpc, yaml, PIL, numpy, cv2"' in check


@pytest.fixture
def wrapper(tmp_path):
    script = tmp_path / "deploy/run_infra_matrix.sh"
    script.parent.mkdir()
    if (ROOT / "deploy/run_infra_matrix.sh").exists():
        shutil.copyfile(ROOT / "deploy/run_infra_matrix.sh", script)
    source = (ROOT / "deploy/tests/fake_infra_gcloud.py").read_text()
    for fake in (tmp_path / "gcloud", tmp_path / "sudo"):
        fake.write_text(f"#!{sys.executable} -B\n" + source)
        fake.chmod(0o755)
    prefix = tmp_path / "prefix"
    for app in (tmp_path, prefix / "app"):
        (app / UNIT).parent.mkdir(parents=True)
        (app / UNIT).write_text(
            (ROOT / UNIT).read_text().replace("/opt/say-uncheese/app", str(prefix / "app"))
        )
    for binary in (prefix / "venv/bin/python", tmp_path / ".venv/bin/python"):
        binary.parent.mkdir(parents=True)
        binary.write_text(
            """#!/usr/bin/env bash
set -eu
[[ "$1 $2 $3 $4" == "-B -m eval.infra_matrix --out" ]]
if [ "$PWD" != "$FAKE_VM" ]; then
  [[ "$PWD" == "$FAKE_VM/prefix/app" ]]
  [[ "$OPENSHELL_PREFIX" == "$FAKE_VM/prefix/openshell" ]]
fi
echo "$*" > "$FAKE_VM/ran"
# A child that reads stdin must not swallow the rest of the remote script.
if [[ "${FAKE_STDIN_READER:-}" == python ]]; then cat >> "$FAKE_VM/stdin"; fi
mkdir -p "$5"
cp "$FAKE_VM/report" "$5/summary.json"
echo proof > "$5/extra"
exit "$(cat "$FAKE_VM/code")"
"""
        )
        binary.chmod(0o755)

    def run(*args, fault="", code=0, **options):
        assert script.exists(), "missing infra wrapper"
        guarded = "--with-guard" in args
        keys = BASE + (["bindings"] if guarded else []) + ["cleanup"]
        rows = {key: {"status": "PASS", "evidence": {"ok": True}} for key in keys}
        if code:
            rows["policy"]["status"] = "FAIL"
        report = {
            "rows": rows,
            "with_guard": guarded,
            "counts": {"PASS": len(rows) - bool(code), "FAIL": int(bool(code))},
        }
        if fault == "short":
            del rows["cleanup"]
        if fault == "unguarded":
            report["with_guard"] = False
        if fault == "failed":
            rows["policy"]["status"] = "FAIL"
        (tmp_path / "report").write_text(json.dumps(report))
        (tmp_path / "code").write_text(str(code))
        return subprocess.run(
            ["bash", script, *args],
            cwd=tmp_path,
            env={
                "PATH": f"{tmp_path}:{Path(sys.executable).parent}:{os.environ['PATH']}",
                "FAKE_VM": str(tmp_path),
                "FAIL_TRANSFER": fault,
                **options,
            },
            text=True,
            capture_output=True,
            timeout=10,
        )

    return run


@pytest.mark.parametrize(
    "args", [(), ("--with-guard",), ("bad;name",), ("vm", "--bad"), ("vm", "--with-guard", "extra")]
)
def test_wrapper_usage(wrapper, tmp_path, args):
    result = wrapper(*args)
    assert result.returncode != 0 and "Usage" in result.stderr
    assert not (tmp_path / "calls").exists()


@pytest.mark.parametrize("code", [0, 17])
def test_wrapper_remote(wrapper, tmp_path, code):
    result = wrapper("test-worker", "--with-guard", code=code)
    assert result.returncode == code, result.stderr
    calls = [json.loads(line) for line in (tmp_path / "calls").read_text().splitlines()]
    assert [call[1] for call in calls] == ["ssh", "scp", "ssh"]
    for call in calls:
        assert call[2:7] == [
            "--project",
            "say-uncheese-2026",
            "--zone",
            "us-east1-b",
            "--tunnel-through-iap",
        ]
    assert "eval.infra_matrix" not in (tmp_path / "as-gateway").read_text()
    assert (tmp_path / "ran").read_text().strip().endswith("--with-guard")
    [summary] = (tmp_path / ".run/infra-matrix").glob("*/summary.json")
    assert summary.read_bytes() == (tmp_path / "report").read_bytes()
    assert (summary.parent / "extra").read_text() == "proof\n"
    assert ("FAIL policy" if code else "PASS policy") in result.stdout
    assert not list(tmp_path.glob("su-infra-*"))


@pytest.mark.parametrize("fault", ["scp", "missing", "empty", "short", "unguarded", "failed"])
def test_wrapper_bad_copy(wrapper, tmp_path, fault):
    result = wrapper(
        "test-worker", "--with-guard", fault=fault, PROJECT="alternate", ZONE="different"
    )
    assert result.returncode != 0
    calls = [json.loads(line) for line in (tmp_path / "calls").read_text().splitlines()]
    assert any(call[1] == "scp" for call in calls)
    assert all("alternate" in call and "different" in call for call in calls)


@pytest.mark.parametrize("target", ["test-worker", "local"])
def test_matrix_worker_properties(wrapper, tmp_path, target):
    app = tmp_path if target == "local" else tmp_path / "prefix/app"
    unit = app / UNIT
    # Change one value and add a directive so a copied list cannot pass.
    text = unit.read_text().replace("UMask=0077", "UMask=0027\nProtectClock=yes")
    unit.write_text(text)
    service = text.split("[Service]\n")[1].split("[Install]")[0]
    lifecycle = {
        "Type",
        "ExecStart",
        "ExecStartPost",
        "Restart",
        "KillMode",
        "TimeoutStartSec",
        "TimeoutStopSec",
        "RuntimeDirectory",
        "RuntimeDirectoryMode",
        "Environment",
        "EnvironmentFile",
        "LoadCredential",
        "WorkingDirectory",
    }
    expected = [
        line
        for line in service.splitlines()
        if line and not line.startswith("#") and line.partition("=")[0] not in lifecycle
    ]
    assert "User=uncheese-gw" in expected and "ProtectClock=yes" in expected
    result = wrapper(target, "--with-guard")
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "units").is_file(), "matrix bypassed systemd-run"
    [args] = [json.loads(line) for line in (tmp_path / "units").read_text().splitlines()]
    assert args[:4] == ["systemd-run", "--wait", "--pipe", "--collect"]
    end = args.index("--")
    properties = [
        arg.removeprefix("--property=") for arg in args[:end] if arg.startswith("--property=")
    ]
    assert sorted(properties) == sorted([*expected, f"WorkingDirectory={app}"])
    assert args[end + 2 : end + 6] == ["-B", "-m", "eval.infra_matrix", "--out"]
    assert args[-1] == "--with-guard"


def test_matrix_missing_user(wrapper, tmp_path):
    unit = tmp_path / "prefix/app" / UNIT
    unit.write_text(unit.read_text().replace("User=uncheese-gw", ""))
    result = wrapper("test-worker")
    assert result.returncode != 0
    assert not (tmp_path / "units").exists()
    assert not (tmp_path / "ran").exists()


def test_wrapper_local(wrapper, tmp_path):
    result = wrapper("local")
    assert result.returncode == 0, result.stderr
    assert "PASS pins" in result.stdout and "bindings" not in result.stdout
    assert "--with-guard" not in (tmp_path / "ran").read_text()
    assert not (tmp_path / "calls").exists()


def test_venv_lock_names_are_normalized(tmp_path, provision_venv):
    lock = tmp_path / "requirements-worker.txt"
    lock.write_text("Typing_Extensions==4.16.0 \\\n    --hash=sha256:" + "0" * 64 + "\n")
    for _ in range(2):
        provision_venv().check_returncode()
    assert len((tmp_path / "installs").read_text().splitlines()) == 1


@pytest.mark.parametrize("reader", ["mkdir", "sudo", "python"])
@pytest.mark.parametrize("code", [0, 17])
def test_wrapper_remote_survives_a_stdin_reader(wrapper, tmp_path, reader, code):
    result = wrapper("test-worker", code=code, FAKE_STDIN_READER=reader)
    assert (tmp_path / "stdin").read_bytes() == b""
    assert result.returncode == code, result.stderr
    assert "rm -rf -- " in (tmp_path / "as-gateway").read_text()
    [summary] = (tmp_path / ".run/infra-matrix").glob("*/summary.json")
    assert summary.read_bytes() == (tmp_path / "report").read_bytes()
