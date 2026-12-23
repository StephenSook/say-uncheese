"""One private gateway and one consent ledger per live case."""

import json
import subprocess
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4
from wsgiref.simple_server import make_server

import grpc

from services.broker import rebuild
from services.broker.gateway import (
    GUARD_INIT_LINE,
    Gateway,
    child_env,
    docker_container_ids,
    ocsf_records,
)
from services.broker.helpers import _stamp
from services.broker.takeback import GatewayPolicies, still_granted
from services.card_intake.server import IntakeApp, _QuietHandler, _ThreadedServer
from services.guard.gen import datamodel_pb2 as dm
from services.guard.gen import openshell_pb2 as api
from services.guard.gen import openshell_pb2_grpc as rpc
from services.guard.gen import sandbox_pb2 as sb
from services.ledger import Ledger
from services.renderer_py import render as cards
from tests.live.test_guarded_gateway import REPO, WORKER
from tests.renderer.fixtures import snowman

IMAGE = "say-uncheese-sandbox:live"
BASE = REPO / "policy/helper.base.yaml"
STAMP = _stamp()
ASSET = cards.digest(snowman())
TEMPLATE = "globe-v1"
PICTURE = dict(host="pictures.example.org", port=443, method="GET", path="/p/snowman")
SCOPE = dm.WorkspaceSelector(workspace="default")


@contextmanager
def evidence(test, root=REPO / "evidence/openshell-live", *, failure=None):
    """Checkpoint each observation. Only the keyless visit supplies failure details."""
    path = root / STAMP / f"{test}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"test": test, "outcome": "running", "events": []}
    lock = threading.Lock()
    start = time.monotonic_ns()

    def save():
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(data, indent=2) + "\n")
        temp.replace(path)

    def record(event, **fields):
        with lock:
            elapsed = (time.monotonic_ns() - start) / 1e6
            data["events"].append(dict(event=event, elapsed_ms=elapsed, **fields))
            save()

    save()
    try:
        yield record
    except BaseException as exc:
        data.update(outcome="failed", error=type(exc).__name__)
        if failure:
            data["error"] = failure.get("error", data["error"])
            data["logs"] = failure["logs"]
        raise
    else:
        data["outcome"] = "passed"
    finally:
        save()


def prepare(ledger, names):
    for name in names:
        rebuild.prepare_card(ledger, name, ASSET, TEMPLATE)
    revision = ledger.grant(ASSET)
    return [rebuild.queue_card(ledger, name, ASSET, revision) for name in names]


def grant(name, path=PICTURE["path"]):
    request = api.UpdateConfigRequest(sandbox=name, workspace_scope=SCOPE)
    add = request.merge_operations.add().add_rule
    add.rule_name = add.rule.name = "picture"
    add.rule.binaries.add(path=WORKER)
    endpoint = add.rule.endpoints.add(
        host=PICTURE["host"],
        port=443,
        protocol="rest",
        enforcement=sb.NETWORK_ENFORCEMENT_MODE_ENFORCE,
    )
    endpoint.rules.add(allow=sb.L7Allow(method="GET", path=path))
    return request


def call(method, request):
    try:
        return grpc.StatusCode.OK, method(request, timeout=20)
    except grpc.RpcError as exc:
        return exc.code(), None


def restart(gw, *extra):
    """Start the same guard on its private socket and wait for a real Describe reply."""
    assert gw._guard.poll() is not None
    (gw.state / "guard/guard.sock").unlink(missing_ok=True)
    with (gw.state / "guard.log").open("a") as log:
        gw._guard = subprocess.Popen(
            [*gw._guard.args, *extra],
            cwd=REPO,
            env=gw.env(),
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    end = time.monotonic() + 10
    while time.monotonic() < end:
        if gw.guarded:
            return gw._guard.pid
        assert gw._guard.poll() is None, "guard exited during restart"
        time.sleep(0.02)
    raise AssertionError("guard did not answer Describe")


class Client:
    def __init__(self, gw, stub, ledger, record):
        self.gw, self.stub, self.ledger, self.record = gw, stub, ledger, record
        self.policies = GatewayPolicies(gw)
        self.names = set()

    def create(self, label, policy=BASE):
        self.names.add(label)
        self.gw.create_sandbox(label, IMAGE, policy)
        node = self.gw.exec(label, "uname", "-n")
        assert node.returncode == 0 and node.stdout.strip()
        self.record("created", sandbox=label, node=node.stdout.strip())
        return node.stdout.strip()

    def capture(self, name):
        events = self.gw.supervisor_ocsf_events(name)
        self.record("supervisor_ocsf", sandbox=name, rows=[observation(e) for e in events])

    def delete(self, name):
        self.capture(name)
        self.gw.run("sandbox", "delete", name, timeout=60)
        self.gw.sandboxes.remove(name)
        self.record("deleted", sandbox=name)

    def enable_creation_probe(self):
        # With withdrawals, CreateSandbox must check for a global override.
        self.create("su-probe")
        self.gw._terminate(self.gw._guard)
        pid = restart(self.gw, "--policy-probe", "su-probe")
        self.record("policy_probe", pid=pid)

    def withdraw(self, rule=PICTURE):
        receipt = self.ledger.take_back(ASSET, rule=rule)
        self.record("withdraw", revision=receipt.revision, replacements=receipt.replacements)
        return receipt

    def read(self, name, rule=PICTURE, *, present=False, floor=0):
        got = self.policies.effective(name)
        left = still_granted(got.policy, rule)
        self.record("readback", sandbox=name, version=got.version, grants=left, problem=got.problem)
        assert not got.problem and got.version >= floor
        assert left == (["picture"] if present else [])
        return got

    def write(self, name, path=PICTURE["path"]):
        sent = time.monotonic_ns()
        status, reply = call(self.stub.UpdateConfig, grant(name, path))
        self.record(
            "UpdateConfig",
            sent_ns=sent,
            answered_ns=time.monotonic_ns(),
            sandbox=name,
            path=path,
            status=status.name,
            version=reply.version if reply is not None else None,
        )
        return status

    def allow(self, name, path=PICTURE["path"]):
        assert self.write(name, path) == grpc.StatusCode.OK
        got = self.read(name, PICTURE | {"path": path}, present=True)
        (endpoint,) = got.policy.network_policies["picture"].endpoints
        (rule,) = endpoint.rules
        assert (endpoint.host, rule.allow.method, rule.allow.path) == (PICTURE["host"], "GET", path)

    def cut(self, name, rule=PICTURE):
        version = self.policies.push(name, BASE)
        self.record("loaded", sandbox=name, version=version)
        self.read(name, rule, floor=version)
        return version

    def decisions(self, offset=0):
        path, _ = self.gw.decisions_since
        return [json.loads(line) for line in path.read_bytes()[offset:].splitlines()]

    def refused(self, name):
        path, _ = self.gw.decisions_since
        offset = path.stat().st_size
        assert self.write(name) == grpc.StatusCode.PERMISSION_DENIED
        (row,) = self.decisions(offset)
        assert row["binding_id"] == "validate-UpdateConfig" and row["decision"] == "deny"
        assert row["matched_rule_id"] == f"p-{self.ledger.revision}"
        self.read(name)


def observation(event):
    """Keep the fields needed for comparison, excluding free text and headers."""
    row = {k: event[k] for k in ("time", "class_name", "action", "state", "status") if k in event}
    for section, fields in (
        (event.get("actor", {}).get("process", {}), ("pid", "created_time", "start_time")),
        (event.get("dst_endpoint", {}), ("domain", "port")),
        (event.get("api", {}), ("operation",)),
    ):
        row.update({k: section[k] for k in fields if k in section})
    return row


def _cleanup(gw, names, record):
    report = gw.stop()
    # A failed create can leave containers before Gateway records the name.
    for name in names:
        filters = ("--filter", f"label=openshell.ai/sandbox-name={name}")
        ids = set(docker_container_ids(*filters)) - gw.containers_before
        if ids:
            subprocess.run(
                ["docker", "rm", "-f", *ids],
                env=child_env(),
                capture_output=True,
                check=False,
                timeout=60,
            )
    left = gw.leftover_containers()
    record(
        "teardown",
        deleted=report["sandboxes_deleted"],
        errors=report["errors"],
        leftover_count=len(left),
    )
    assert not report["errors"] and not left, report["errors"]


@contextmanager
def gateway(work, record, *, guarded=True, gateway_type=Gateway):
    log = work / "logs"
    path = work / "private/ledger.db"
    path.parent.mkdir(parents=True, mode=0o700)
    gw = gateway_type(
        name=f"su-{uuid4().hex[:8]}", evidence=log, guard_ledger=path if guarded else None
    )
    client = None
    try:
        gw.start()
        try:
            assert gw.guarded is guarded
            record(
                "boot",
                guarded=guarded,
                pid=gw.proc.pid,
                guard_pid=gw._guard.pid if gw._guard else None,
            )
            with closing(Ledger(path)) as ledger, gw.channel() as channel:
                client = Client(gw, rpc.OpenShellStub(channel), ledger, record)
                try:
                    yield client
                finally:
                    for name in gw.sandboxes:
                        client.capture(name)
                    record("gateway_ocsf", rows=[observation(e) for e in gw.gateway_ocsf_events()])
        finally:
            _cleanup(gw, client.names if client else set(), record)
    finally:
        # Export only the guard's own bounded fields and selected log lines.
        if (log / "decisions.jsonl").exists():
            rows = (log / "decisions.jsonl").read_text().splitlines()
            record("decisions", rows=[json.loads(row) for row in rows])
        if (log / "gateway.log").exists():
            lines = ocsf_records((log / "gateway.log").read_text())
            record(
                "gateway",
                lines=[line for line in lines if GUARD_INIT_LINE.fullmatch(line)],
                failed_closed=sum("gateway interceptor failed closed" in line for line in lines),
            )


@contextmanager
def intake(app: IntakeApp, port=8091):
    with make_server("127.0.0.1", port, app, _ThreadedServer, _QuietHandler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield app
        finally:
            server.shutdown()
            thread.join()


def clean_card(client, app, name, node, job):
    app.register(job, name, None, [TEMPLATE], node)
    result = client.gw.exec(name, WORKER, job, TEMPLATE)
    client.record(
        "worker", job=job, sandbox=name, exit=result.returncode, requests=app.requests(job)
    )
    assert result.returncode == 0 and result.stdout.strip() == "CARD_READY"
    (card,) = app.cards(job)
    assert card["photo_sha256"] is None and card["recipe_id"] == TEMPLATE
    return Path(card["path"]).read_bytes()
