"""Check a Linux worker with one fresh OpenShell sandbox and no model."""

import argparse
import errno
import hashlib
import json
import os
import re
import subprocess
import tempfile
import tomllib
from pathlib import Path
from uuid import uuid4

from services.broker.gateway import Gateway
from services.broker.takeback import GatewayPolicies
from services.guard import guard

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "policy/helper.base.yaml"
LSM = Path("/sys/kernel/security/lsm")
IMAGE = "say-uncheese-sandbox:infra"
BASE = ("pins", "gateway", "policy", "control_dir", "write_outside", "write_inside")

# A broken exec, missing executable or read-only mount must not count as a denial.
WRITE = """
import sys
try:
    with open(sys.argv[1], "xb") as file:
        file.write(sys.argv[2].encode())
except PermissionError as error:
    print("denied", error.errno)
    sys.exit(1)
"""
CHECK_FILE = """
import os, sys
try:
    os.lstat(sys.argv[1])
except FileNotFoundError:
    print("absent")
else:
    print("present")
"""


def pins(evidence, gw, versions):
    lock = (ROOT / "versions.lock").read_text()
    expected = dict(line.split("=", 1) for line in lock.splitlines())["openshell"]
    evidence.update(expected=expected, versions=versions)
    for key, args in (
        ("openshell", [str(gw.cli), "--version"]),
        ("docker", ["docker", "--version"]),
        ("kernel", ["uname", "-r"]),
    ):
        out = subprocess.run(args, capture_output=True, text=True, timeout=30)
        if out.returncode or not out.stdout.strip():
            evidence.update(command=key, exit=out.returncode)
            return False
        versions[key] = out.stdout.strip()
    evidence["lsm"] = LSM.read_text().strip().split(",")
    version = re.sub(r"^openshell\s+", "", versions["openshell"], flags=re.I)
    return bool(expected) and version == expected and "landlock" in evidence["lsm"]


def start(evidence, gw, guarded):
    evidence["with_guard"] = guarded
    gw.start()
    evidence["started"] = True
    return True


def bindings(evidence, gw):
    # Gateway.start sets global settings before returning. Those calls name the
    # interceptor. The earlier plan line reports only the total binding count.
    log = gw.tail_log(n=10000)
    config = tomllib.loads(Path(guard.__file__).with_name("manifest.toml").read_text())
    (entry,) = config["openshell"]["gateway"]["interceptors"]
    selectors = [row["rpc"] for row in entry["bindings"]]
    counts = re.findall(
        r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z  INFO "
        r"openshell_gateway_interceptors::plan: gateway interceptors initialized "
        r"bindings=(\d+) profile_sources=0$",
        log,
        re.MULTILINE,
    )
    named = (
        "openshell_gateway_interceptors::runtime: gateway interceptor evaluated "
        f"interceptor={guard.NAME} binding_id=" in log
    )
    evidence.update(
        interceptor=guard.NAME,
        named=named,
        expected=len(selectors),
        observed=[int(n) for n in counts],
        alive=gw.guard_alive(),
    )
    return (
        named
        and evidence["alive"]
        and entry["name"] == guard.NAME
        and len(set(selectors)) == len(selectors) > 0
        and evidence["observed"] == [len(selectors)]
    )


def policy(evidence, gw, name):
    evidence.update(sandbox=name, sha256=hashlib.sha256(POLICY.read_bytes()).hexdigest())
    # The worker unit hides HOME (ProtectHome), so the docker CLI cannot load ~/.docker
    # and never finds the buildx plugin; the legacy builder then refuses COPY --chmod.
    with tempfile.TemporaryDirectory(prefix="su-docker-config-") as config:
        build = subprocess.run(
            ["docker", "build", "-q", "-t", IMAGE, str(ROOT / "sandbox")],
            capture_output=True,
            text=True,
            timeout=900,
            env={**os.environ, "DOCKER_CONFIG": config},
        )
    evidence["build_exit"] = build.returncode
    if build.returncode:
        lines = (build.stderr or "").strip().splitlines()
        evidence["build_error"] = lines[-1][:300] if lines else ""
        return False
    gw.create_sandbox(name, IMAGE, POLICY)
    evidence["readback"] = "CANNOT VERIFY"
    effective = GatewayPolicies(gw).effective(name)
    mode = effective.policy.landlock.compatibility
    evidence.update(version=effective.version, problem=effective.problem)
    if effective.problem or not mode:
        return False
    evidence["readback"] = mode
    return mode == "hard_requirement"


def control_dir(evidence, gw, name):
    out = gw.exec(name, "stat", "-c", "%a", "/var/tmp")
    evidence.update(exit=out.returncode, mode=out.stdout.strip())
    return out.returncode == 0 and evidence["mode"] == "1777"


def write(evidence, gw, name, directory):
    path = f"{directory}/{uuid4().hex}"
    payload = uuid4().hex
    evidence.update(sandbox=name, path=path)
    out = gw.exec(name, "python3", "-B", "-c", WRITE, path, payload)
    evidence["write_exit"] = out.returncode
    if directory == "/var/tmp":
        check = gw.exec(name, "python3", "-B", "-c", CHECK_FILE, path)
        evidence.update(
            # Landlock refuses with EACCES. EPERM would point at another layer.
            denied=out.stdout.strip() == f"denied {errno.EACCES}",
            stat_exit=check.returncode,
            absent=check.stdout.strip() == "absent",
        )
        return (
            out.returncode > 0
            and evidence["denied"]
            and check.returncode == 0
            and evidence["absent"]
        )
    read = gw.exec(name, "cat", path)
    evidence.update(read_exit=read.returncode, same_bytes=read.stdout == payload)
    return out.returncode == read.returncode == 0 and evidence["same_bytes"]


def cleanup(evidence, gw, name, guarded):
    report = gw.stop()
    evidence.update(
        errors=report["errors"],
        deleted=report["sandboxes_deleted"],
        gateway_exit=report["gateway_exit"],
        guard_exit=report.get("guard_exit"),
        leftovers=gw.leftover_containers(),
    )
    return (
        evidence["errors"] == []
        and evidence["deleted"] == [name]
        and evidence["gateway_exit"] is not None
        and (not guarded or evidence["guard_exit"] is not None)
        and evidence["leftovers"] == []
    )


def summarize(rows, versions, guarded):
    expected = (*BASE, "bindings", "cleanup") if guarded else (*BASE, "cleanup")
    missing = {"status": "FAIL", "evidence": {"error": "check did not run"}}
    ordered = {key: rows.get(key, missing) for key in expected}
    passed = sum(row["status"] == "PASS" for row in ordered.values())
    counts = {"PASS": passed, "FAIL": len(expected) - passed}
    return {"rows": ordered, "counts": counts, "versions": versions, "with_guard": guarded}


def run(gw, guarded):
    rows = {}
    versions = {}
    # OpenShell caps sandbox names at 19 characters: "su-infra-" plus 10 hex digits.
    name = f"su-infra-{uuid4().hex[:10]}"

    def check(key, probe, *args):
        evidence = {}
        try:
            ok = probe(evidence, gw, *args)
        except Exception as exc:
            # Command errors may contain private logs. Only record the error type.
            evidence["error"] = type(exc).__name__
            ok = False
        rows[key] = {"status": "PASS" if ok else "FAIL", "evidence": evidence}
        return ok

    try:
        if check("pins", pins, versions) and check("gateway", start, guarded):
            if guarded:
                check("bindings", bindings)
            if check("policy", policy, name):
                if check("control_dir", control_dir, name):
                    check("write_outside", write, name, "/var/tmp")
                check("write_inside", write, name, "/sandbox")
    finally:
        check("cleanup", cleanup, name, guarded)
    return summarize(rows, versions, guarded)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--with-guard", action="store_true")
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    target = args.out / "summary.json"
    target.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory() as private:
        ledger = Path(private) / "ledger.db" if args.with_guard else None
        report = run(Gateway(guard_ledger=ledger), args.with_guard)
    target.write_text(json.dumps(report, indent=2) + "\n")
    for key, row in report["rows"].items():
        print(row["status"], key, json.dumps(row["evidence"]))
    return int(report["counts"]["FAIL"] != 0)


if __name__ == "__main__":
    raise SystemExit(main())
