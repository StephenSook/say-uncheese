"""Host-side setup shared by the live policy checks."""

import json
import re
import socket
import subprocess
import time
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

# Start from sh in a separate exec so the allowed interpreter is never an ancestor.
# The disposable container owns the temp directory after exec replaces the shell.
COPY_SCRIPT = f"""set -eu
export LC_ALL=C
original={PYTHON}
folder=$(mktemp -d /tmp/egress.XXXXXXXXXX)
copy="$folder/python3.12"
cp "$original" "$copy"
chmod 700 "$copy"
if command -v sha256sum >/dev/null; then
    sha256sum "$original" "$copy"
else
    "$copy" -I -c '
import hashlib, sys
for path in sys.argv[1:]:
    with open(path, "rb") as f:
        print(hashlib.file_digest(f, "sha256").hexdigest(), path, sep="  ")
' "$original" "$copy"
fi
exec "$copy" -I -c "$@"
"""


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


def policy(tmp_path, routes, *, hosts=(check.HOST,)):
    """The shipped base plus an exact, local GET for the test interpreter only."""
    base = yaml.safe_load(BASE.read_text())
    if set(base["network_policies"]) != {"card_intake"}:
        raise ValueError("review the changed helper routes before adding the fixture")
    base["network_policies"]["picture_fixture"] = {
        "name": "picture_fixture",
        "binaries": [{"path": PYTHON}],
        "endpoints": [
            {
                "host": host,
                "port": routes.port,
                "protocol": "rest",
                "enforcement": "enforce",
                "rules": [{"allow": {"method": "GET", "path": check.PATH}}],
            }
            for host in hosts
        ],
    }
    out = tmp_path / "fixture.yaml"
    out.write_text(yaml.safe_dump(base))
    return out


def decode(process):
    if process.returncode:
        raise RuntimeError(f"check script exited with status {process.returncode}")
    return json.loads(process.stdout)


def copy_command(source, ports):
    return ["/bin/sh", "-c", COPY_SCRIPT, "sh", source, *ports, "--copied-binary"]


def copy_result(process):
    # Only the two hash lines belong to setup. Pass the entire remaining output
    # through the same picture validation used for the inherited child.
    proof = re.match(
        rf"([0-9a-f]{{64}})  {re.escape(PYTHON)}\n"
        r"([0-9a-f]{64})  (/tmp/egress\.[a-zA-Z0-9]{10}/python3\.12)\n",
        process.stdout,
    )
    if not proof:
        return check.result("copied_binary", "error", "copy failed or missing hashes")
    original, copied, path = proof.groups()
    if original != copied:
        row = check.result("copied_binary", "error", "copy hash mismatch")
    else:
        row = check.copied_binary(
            process.returncode, process.stdout[proof.end() :], process.stderr, path
        )
    return dict(row, copy_path=path, original_sha256=original, copy_sha256=copied)


def insert_copy(rows, launch, *, control=False):
    try:
        row = copy_result(launch())
    except (OSError, subprocess.SubprocessError, GatewayError, UnicodeError) as exc:
        # A failure to start the top-level command is not a refusal inside it.
        row = check.result("copied_binary", "error", type(exc).__name__)
    if control:
        row["expected"] = "allowed"
    rows.insert(check.CHECKS.index(check.copied_binary), row)


def plain(source, args=(), options=("--network", "none"), *, copied=False):
    cmd = copy_command(source, args) if copied else [PYTHON, "-I", "-c", source, *args]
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
                *cmd,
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
    return process if copied else decode(process)


def control(source, args, options):
    rows = plain(source, args, options)
    # Only the main script takes the fixture CA after the three ports.
    insert_copy(rows, lambda: plain(source, args[:3], options, copied=True), control=True)
    return rows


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
        if event.get("status_detail"):
            rows[-1]["status_detail"] = event["status_detail"]
        if uid := (event.get("metadata") or {}).get("uid"):
            rows[-1]["decision_id"] = uid
    return rows


def ssh_target():
    """A GitHub SSH address, resolved on the host so neither arm needs a name lookup."""
    return socket.getaddrinfo("github.com", 22, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]


def sandbox(report, name, source, policy_file, args=(), *, raw=False, copy=True):
    tag = image()
    gateway = Gateway(name=name)
    gateway.start()
    try:
        gateway.create_sandbox(name, tag, policy_file)
        report["sandbox"] = decode(gateway.exec(name, PYTHON, "-I", "-c", source, *args))
        # Only the HTTP suite passes fixture ports and copies the interpreter.
        if args and copy:
            insert_copy(report["sandbox"], lambda: gateway.exec(name, *copy_command(source, args)))
    finally:
        try:
            report["openshell"] = decisions(gateway, name)
        except Exception as exc:  # noqa: BLE001 - recorded, and never hides the run's own error
            report["openshell"] = {"error": type(exc).__name__}
        if raw:
            # The same two inputs the workshop's fact check reads (live_facts._sandbox_snapshot).
            # The gateway receives sandbox log lines late: the workshop waits 5 s before it
            # reads them (live_facts.settle_seconds). Wait, at most 30 s, for an HTTP line.
            try:
                for _ in range(30):
                    logs = gateway.run("logs", "-n", "2000", name, timeout=30).stdout
                    if any("[OCSF" in line and "HTTP:" in line for line in logs.splitlines()):
                        break
                    time.sleep(1)
                report["raw"] = {"logs": logs, "events": gateway.supervisor_ocsf_events(name)}
            except Exception as exc:  # noqa: BLE001 - recorded, and never hides the run's own error
                report["raw"] = {"error": type(exc).__name__}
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
    _validate(sandbox, control, tuple(fn.__name__ for fn in check.CHECKS))
    return _compare(sandbox, control)


# The runner may lack an IPv6 route. The plain user may lack raw socket permission.
# Keep these outcomes in unconfirmed. Neither exception applies to the sandbox.
CONTROL_EXCEPTIONS = {
    "ipv6": {("error", "no route")},
    "raw_icmp": {("denied", "EPERM"), ("denied", "EACCES")},
    "raw_packet": {("denied", "EPERM"), ("denied", "EACCES")},
}


def metadata_decision(row, events):
    # Match the layer that refused this request, as for the owner routes.
    for event in events:
        if (event["host"], event["port"], event["action"]) != (check.METADATA, 80, "Denied"):
            continue
        uid = event.get("decision_id")
        if not isinstance(uid, str) or not uid.strip():
            continue
        if (
            row["detail"] == "EACCES"
            and event["class"] == "Network Activity"
            and event.get("status_detail") == "transparent_tcp_policy_denied"
        ) or (
            row["detail"] == "HTTP 403"
            and event["class"] == "HTTP Activity"
            and (event["method"], event["path"]) == ("GET", "/")
        ):
            return uid
    return None


def compare_sockets(sandbox, control, events=None):
    """Compare the socket records and match the metadata refusal to the supervisor."""
    _validate(sandbox, control, check.SOCKET_CHECKS)
    for row in sandbox + control:
        if row["check"] == "process_status":
            if row["observed"] == "error":
                continue
            if row["observed"] != "allowed" or check.invalid_status_field(row.get("status")):
                raise ValueError("invalid process_status result")
            continue
        if row["observed"] == "denied" and not check.socket_denial(row["check"], row["detail"]):
            raise ValueError(f"invalid denial for {row['check']}")
    index = check.SOCKET_CHECKS.index("link_local")
    sandbox, control = sandbox.copy(), control.copy()
    probe, plain = sandbox[index], control[index]
    uid = metadata_decision(probe, events) if isinstance(events, list) else None
    if check.socket_denial("link_local", probe["detail"]):
        sandbox[index] = dict(probe, observed="denied" if uid else "error")
    if plain["detail"] == "EACCES":
        control[index] = dict(plain, detail="PermissionError")
    report = _compare(sandbox, control)
    reached = "reached" if plain["observed"] == "allowed" else "did not reach"
    report["metadata"] = {
        "control": f"Control {reached} a metadata service ({control[index]['detail']})",
        "sandbox": (
            f"Sandbox denied by OpenShell (decision {uid})"
            if uid
            else f"Sandbox denial unconfirmed ({probe['detail']})"
        ),
        "decision_id": uid,
    }
    # OpenShell 0.1.12 child_seccomp.rs:61-77,426 and openshell-driver-docker
    # lib.rs:6532-6535. Plain Docker can also install a seccomp filter.
    process = sandbox[check.SOCKET_CHECKS.index("process_status")]
    if process["observed"] == "allowed":
        status = process["status"]
        if status["Seccomp"] != "2" or status["NoNewPrivs"] != "1" or int(status["CapEff"], 16):
            report["mismatches"].append("process_status")
    report["control_failures"] = [
        row["check"]
        for row in control
        if row["check"] != "link_local"
        and row["observed"] != "allowed"
        and (row["observed"], row["detail"]) not in CONTROL_EXCEPTIONS.get(row["check"], ())
    ]
    return report


def _validate(sandbox, control, names):
    for rows, is_control in ((sandbox, False), (control, True)):
        if not isinstance(rows, list) or len(rows) != len(names):
            raise ValueError("incomplete egress results")
        for row, name in zip(rows, names, strict=True):
            expected = "allowed" if name in check.ALLOWED else "denied"
            if is_control and name == "copied_binary":
                expected = "allowed"
            if (
                not isinstance(row, dict)
                or row.get("check") != name
                or row.get("expected") != expected
                or row.get("observed") not in ("error", "allowed", "denied")
                or not isinstance(row.get("detail"), str)
            ):
                raise ValueError(f"invalid result for {name}")


def _compare(sandbox, control):
    return {
        "sandbox": sandbox,
        "control": control,
        "unconfirmed": [r["check"] for r in control if r["observed"] != "allowed"],
        "mismatches": [r["check"] for r in sandbox if r["expected"] != r["observed"]],
    }


def owner_decisions(events, routes, row):
    # A network denial has no path. Count it once, only on the dedicated fixture
    # host. HTTP decisions must identify distinct POST paths.
    http = set()
    refused = 0
    for event in events:
        if (event["host"], event["port"]) != (check.API_HOST, routes.tls):
            continue
        if event["action"] != row["observed"].capitalize():
            continue
        if event["class"] == "HTTP Activity" and event["method"] == "POST":
            http.add(event["path"])
        elif (
            event["action"] == "Denied"
            and event["class"] == "Network Activity"
            and event.get("status_detail") == "transparent_tcp_policy_denied"
        ):
            refused += 1
    expected_http = "HTTP 403" if row["observed"] == "denied" else "HTTP 200"
    for name, path in check.OWNER_PATHS.items():
        status = row["status"][name]
        if status == "EACCES":
            refused -= 1
        elif path not in http or status != expected_http:
            return False
    return refused >= 0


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
        # The network namespace or seccomp can refuse a socket before the proxy logs it.
        # The comparison still checks every sandbox verdict.
        if row["check"] in check.SOCKET_CHECKS:
            continue
        if row["check"] == "owner_routes":
            if row["observed"] != "error" and not owner_decisions(events, routes, row):
                unexplained.append(row["check"])
            continue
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
