"""Host-side setup shared by the live policy checks."""

import json
import subprocess
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import cache
from pathlib import Path

import yaml

from services.broker.gateway import Gateway, child_env, docker_container_ids
from tests.egress import check

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "policy/helper.base.yaml"
EVIDENCE = ROOT / "evidence/egress"
PYTHON = "/usr/bin/python3.12"


@cache
def image():
    tag = "say-uncheese-sandbox:egress"
    subprocess.run(
        ["docker", "build", "-q", "-t", tag, str(ROOT / "sandbox")],
        check=True,
        env=child_env(),
        timeout=900,
    )
    return tag


def policy(tmp_path, routes):
    """The shipped base plus an exact, local GET for the test interpreter only."""
    base = yaml.safe_load(BASE.read_text())
    if set(base["network_policies"]) != {"card_intake"}:
        raise ValueError("review the changed helper routes before adding the fixture")
    base["network_policies"]["picture_fixture"] = {
        "name": "picture_fixture",
        "binaries": [{"path": PYTHON}],
        "endpoints": [
            {
                "host": check.HOST,
                "port": routes.port,
                "protocol": "rest",
                "enforcement": "enforce",
                "rules": [{"allow": {"method": "GET", "path": check.PATH}}],
            }
        ],
    }
    out = tmp_path / "fixture.yaml"
    out.write_text(yaml.safe_dump(base))
    return out


def decode(process):
    if process.returncode:
        raise RuntimeError(f"check script exited with status {process.returncode}")
    return json.loads(process.stdout)


def plain(source, args=(), options=("--network", "none")):
    name = f"su-egress-plain-{uuid.uuid4().hex[:12]}"
    try:
        process = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--name",
                name,
                "--user",
                "1000:1000",
                *options,
                image(),
                PYTHON,
                "-I",
                "-c",
                source,
                *args,
            ],
            env=child_env(),
            capture_output=True,
            text=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        # --rm only removes a container that exits, so remove a stuck one here.
        subprocess.run(
            ["docker", "rm", "-f", name],
            env=child_env(),
            capture_output=True,
            check=False,
            timeout=60,
        )
        raise
    return decode(process)


def sandbox(report, name, source, policy_file, args=()):
    tag = image()
    gateway = Gateway(name=name)
    gateway.start()
    try:
        gateway.create_sandbox(name, tag, policy_file)
        report["sandbox"] = decode(gateway.exec(name, PYTHON, "-I", "-c", source, *args))
    finally:
        cleanup = gateway.stop()
        # A failed create can leave containers before Gateway records the name.
        label = ("--filter", f"label=openshell.ai/sandbox-name={name}")
        ids = set(docker_container_ids(*label)) - gateway.containers_before
        if ids:
            subprocess.run(
                ["docker", "rm", "-f", *sorted(ids)],
                env=child_env(),
                capture_output=True,
                check=False,
                timeout=60,
            )
        if cleanup["errors"] or gateway.leftover_containers():
            raise RuntimeError("incomplete gateway cleanup")


@contextmanager
def record(suffix=""):
    EVIDENCE.mkdir(exist_ok=True, parents=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
    report = {"complete": False}
    try:
        yield report
        report["complete"] = True
    finally:
        with (EVIDENCE / f"{stamp}{suffix}.json").open("x") as out:
            json.dump(report, out, indent=2)
            out.write("\n")


def compare(sandbox, control):
    for rows in sandbox, control:
        if not isinstance(rows, list) or len(rows) != len(check.CHECKS):
            raise ValueError("incomplete egress results")
        for row, fn in zip(rows, check.CHECKS, strict=True):
            expected = "allowed" if fn is check.picture else "denied"
            if (
                not isinstance(row, dict)
                or row.get("check") != fn.__name__
                or row.get("expected") != expected
                or row.get("observed") not in ("error", "allowed", "denied")
                or not isinstance(row.get("detail"), str)
            ):
                raise ValueError(f"invalid result for {fn.__name__}")
    return {
        "sandbox": sandbox,
        "control": control,
        "unconfirmed": [r["check"] for r in control if r["observed"] != "allowed"],
        "mismatches": [r["check"] for r in sandbox if r["expected"] != r["observed"]],
    }
