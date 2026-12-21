"""Host-side setup shared by the live policy checks."""

import json
import subprocess
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from services.broker.gateway import Gateway, GatewayError, child_env, docker_container_ids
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


def decisions(gateway, name):
    """OpenShell's own Network and HTTP Activity events for this sandbox.

    They say which layer allowed or refused each connection, which a client error alone
    cannot. Read them before stop, which removes the supervisor container.
    """
    rows = []
    for event in gateway.supervisor_ocsf_events(name):
        kind = event.get("class_name")
        if kind not in ("Network Activity", "HTTP Activity"):
            continue
        dst = event.get("dst_endpoint") or {}
        request = event.get("http_request") or {}
        rows.append(
            {
                "class": kind,
                "action": event.get("action"),
                "host": (dst.get("domain") or dst.get("hostname") or dst.get("ip") or "").lower(),
                "port": dst.get("port"),
                "method": request.get("http_method"),
                "path": (request.get("url") or {}).get("path"),
                "message": str(event.get("message") or "")[:200],
            }
        )
    return rows


def sandbox(report, name, source, policy_file, args=()):
    tag = image()
    gateway = Gateway(name=name)
    gateway.start()
    try:
        gateway.create_sandbox(name, tag, policy_file)
        report["sandbox"] = decode(gateway.exec(name, PYTHON, "-I", "-c", source, *args))
    finally:
        try:
            report["openshell"] = decisions(gateway, name)
        except Exception as exc:  # noqa: BLE001 - recorded, and never hides the run's own error
            report["openshell"] = {"error": type(exc).__name__}
        cleanup = gateway.stop()
        # A failed create can leave containers before Gateway records the name.
        label = ("--filter", f"label=openshell.ai/sandbox-name={name}")
        try:
            listed = True
            ids = set(docker_container_ids(*label)) - gateway.containers_before
        except GatewayError:
            # Without the list, leftovers cannot be removed, so the run cannot be clean.
            listed, ids = False, set()
        if ids:
            subprocess.run(
                ["docker", "rm", "-f", *sorted(ids)],
                env=child_env(),
                capture_output=True,
                check=False,
                timeout=60,
            )
        leftovers = gateway.leftover_containers()  # Checked even when the list failed.
        if not listed or cleanup["errors"] or leftovers:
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
            expected = "allowed" if fn.__name__ in check.ALLOWED else "denied"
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


def explain(sandbox, events, routes):
    """Checks whose sandbox verdict has no matching decision in OpenShell's own log.

    An allowed route needs OpenShell's HTTP allow for the same method, host, port and
    path. A denied route needs OpenShell's deny for the same host and port, and an HTTP
    deny must also name the same method and path. A name lookup refusal has no port, so
    it never counts. An error verdict is already a mismatch and is skipped here.
    """
    if not isinstance(events, list):
        raise ValueError("OpenShell decisions were not read")
    wanted = check.targets(routes)
    unexplained = []
    for row in sandbox:
        method, url = wanted[row["check"]]
        target = urlsplit(url)

        def same(event, http, method=method, target=target):
            where = (event["host"], event["port"]) == (target.hostname, target.port)
            what = (event["method"], event["path"]) == (method, target.path)
            return where and (what or not http)

        if row["observed"] == "allowed":
            found = any(
                e["action"] == "Allowed" and e["class"] == "HTTP Activity" and same(e, True)
                for e in events
            )
        elif row["observed"] == "denied":
            # A refused exec never made a request for the supervisor to log.
            if row["check"] == "copied_binary" and row["detail"] == check.EXEC_REFUSED:
                continue
            found = any(
                e["action"] == "Denied" and same(e, e["class"] == "HTTP Activity") for e in events
            )
        else:
            continue
        if not found:
            unexplained.append(row["check"])
    return unexplained
