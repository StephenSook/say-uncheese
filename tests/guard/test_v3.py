import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from statistics import median
from threading import Barrier, Event, Lock
from time import perf_counter, sleep

import grpc
import pytest
from google.protobuf.json_format import MessageToDict

from services.guard import ledger_adapter as ledger
from services.guard.gen import gateway_interceptor_pb2 as pb
from services.guard.gen import openshell_pb2 as api
from services.guard.gen import sandbox_pb2 as sb
from services.ledger import Ledger

from .test_guard import (
    BLOCK,
    SCOPE,
    approve,
    chunk,
    denied,
    evaluate,
    network,
    profile_item,
    refused,
    update,
)

PYTHON = "/usr/bin/python3.12"


@pytest.fixture
def withdrawal(state):
    return ledger.change(state, "withdraw", "test", rule=BLOCK)["id"]


def provider(name="album", kind="photos", scope="studio"):
    return {
        "metadata": {"name": name, "workspace": "studio"},
        "type": kind,
        "profile_workspace": scope,
    }


@pytest.fixture
def profiles(gateway):
    gateway.providers["studio", "album"] = provider()
    gateway.profiles["studio", "photos"] = profile_item("photos", "/safe").profile
    gateway.providers["studio", "other"] = provider("other", "public", "")
    gateway.profiles[None, "public"] = profile_item("public", BLOCK.path).profile
    return gateway


def create(*names):
    op = api.CreateSandboxRequest(name="new", workspace_scope=SCOPE)
    op.spec.policy.CopyFrom(update(network("/safe")).policy)
    op.spec.providers.extend(names)
    return op


def attach(name="album"):
    return api.AttachSandboxProviderRequest(sandbox="helper", provider=name, workspace_scope=SCOPE)


@pytest.mark.parametrize(
    "op",
    [
        create("album"),
        attach(),
        api.CreateProviderRequest(provider=provider(), workspace_scope=SCOPE),
        api.UpdateProviderRequest(provider=provider(), workspace_scope=SCOPE),
        api.UpdateProviderRequest(provider=provider(kind="", scope=""), workspace_scope=SCOPE),
        api.ConfigureProviderRefreshRequest(
            provider="album",
            workspace_scope=SCOPE,
            credential_key="PHOTO",
            strategy=api.PROVIDER_CREDENTIAL_REFRESH_STRATEGY_EXTERNAL,
        ),
        api.RotateProviderCredentialRequest(
            provider="album", workspace_scope=SCOPE, credential_key="PHOTO"
        ),
        api.DeleteProviderRefreshRequest(
            provider="album", workspace_scope=SCOPE, credential_key="PHOTO"
        ),
    ],
    ids=lambda op: op.DESCRIPTOR.name,
)
def test_resolved_provider(client, profiles, withdrawal, op):
    assert evaluate(client, op).allowed
    query = api.GetProviderProfileRequest(id="photos", workspace_scope=SCOPE)
    assert query in profiles.calls
    profiles.profiles["studio", "photos"].endpoints.extend(network(host="*.example").endpoints)
    denied(evaluate(client, op), withdrawal)


def test_provider_scope_and_batch(client, profiles, withdrawal):
    profiles.profiles["studio", "public"] = profile_item("public", "/safe").profile
    denied(evaluate(client, create("album", "other")), withdrawal)
    assert api.GetProviderRequest(name="other", workspace_scope=SCOPE) in profiles.calls
    assert api.GetProviderProfileRequest(id="public") in profiles.calls
    denied(evaluate(client, attach("other")), withdrawal)
    profiles.config.policy_source = sb.POLICY_SOURCE_GLOBAL
    profiles.config.policy.CopyFrom(update(network()).policy)
    denied(evaluate(client, create("album")), withdrawal)


def test_update_checks_proposed_profile(client, profiles, withdrawal):
    op = api.UpdateProviderRequest(
        provider=provider(kind="public", scope=""), workspace_scope=SCOPE
    )
    denied(evaluate(client, op), withdrawal)


def test_create_cannot_borrow_existing_type(client, profiles, withdrawal):
    op = api.CreateProviderRequest(provider=provider(kind=""), workspace_scope=SCOPE)
    refused(evaluate(client, op), "CreateProvider", "GetProviderProfile")
    assert not profiles.calls


def test_inline_profile_identity_and_endpoints(client, profiles, withdrawal):
    op = api.UpdateProviderProfilesRequest(
        id="photos",
        workspace_scope=SCOPE,
        expected_resource_version=1,
        profile=profile_item("other", "/safe"),
    )
    refused(evaluate(client, op), "UpdateProviderProfiles", "profile ID")
    op.profile.profile.id = "photos"
    assert evaluate(client, op).allowed
    op.profile.profile.ClearField("endpoints")
    refused(evaluate(client, op), "UpdateProviderProfiles", "endpoints")
    assert not profiles.calls


@pytest.mark.parametrize(
    "fault",
    [
        "missing",
        "wrong_name",
        "wrong_workspace",
        "cross_scope",
        "wrong_id",
        "wrong_scope",
        "empty",
        "bad_port",
        "unresolved_host",
        "denied",
        "timeout",
    ],
)
def test_provider_failure_is_local(client, profiles, withdrawal, fault):
    stored = profiles.providers["studio", "album"]
    profile = profiles.profiles["studio", "photos"]
    if fault == "missing":
        del profiles.profiles["studio", "photos"]
    elif fault == "wrong_name":
        stored["metadata"]["name"] = "other"
    elif fault == "wrong_workspace":
        stored["metadata"]["workspace"] = "elsewhere"
    elif fault == "cross_scope":
        stored["profile_workspace"] = "elsewhere"
        profiles.profiles["elsewhere", "photos"] = profile
    elif fault == "wrong_id":
        profile.id = "other"
    elif fault == "wrong_scope":
        profile.scope = "platform"
    elif fault == "empty":
        profile.ClearField("endpoints")
    elif fault == "bad_port":
        profile.endpoints[0].port = 0
    elif fault == "unresolved_host":
        profile.endpoints[0].host = "{{config.HOST}}"
    else:
        profiles.failure = (
            grpc.StatusCode.PERMISSION_DENIED
            if fault == "denied"
            else grpc.StatusCode.DEADLINE_EXCEEDED
        )
    reply = evaluate(client, attach())
    refused(reply, "AttachSandboxProvider", "cannot inspect")
    assert "private" not in reply.reason
    assert evaluate(client, update(network("/safe"))).allowed
    profiles.failure = None
    profiles.profiles[None, "public"] = profile_item("public", "/safe").profile
    assert evaluate(client, attach("other")).allowed


def test_missing_probe_and_wrong_workspace(client, profiles, withdrawal):
    from services.guard import matching

    validation = pb.ValidateEvaluation()
    validation.proposed_operation.update(MessageToDict(create()))
    reason, key = matching.inspect(
        "CreateSandbox", validation, {withdrawal: [BLOCK]}, profiles.reader
    )
    assert not key and "--policy-probe" in reason
    profiles.config.workspace = "elsewhere"
    refused(evaluate(client, create()), "CreateSandbox", "--policy-probe")
    profiles.config.workspace = "studio"
    profiles.config.global_policy_version = 1
    refused(evaluate(client, create()), "CreateSandbox", "--policy-probe")


def test_shared_read_budget(client, profiles, withdrawal, monkeypatch):
    # The profile reply comes back after the budget shared with GetProvider.
    # Advance only the guard clock so this does not depend on host load.
    from services.guard import matching

    ticks = iter([0, 0, 0.2, 0.2, 0.4])
    monkeypatch.setattr(matching, "monotonic", lambda: next(ticks))
    refused(evaluate(client, attach()), "AttachSandboxProvider", "GetProviderProfile")
    assert profiles.calls == [
        api.GetProviderRequest(workspace_scope=SCOPE, name="album"),
        api.GetProviderProfileRequest(id="photos", workspace_scope=SCOPE),
    ]


def test_platform_profile_does_not_replace_missing_workspace_profile(client, profiles, withdrawal):
    profiles.profiles[None, "photos"] = profiles.profiles.pop(("studio", "photos"))
    refused(evaluate(client, attach()), "AttachSandboxProvider", "GetProviderProfile")
    assert profiles.calls[-1] == api.GetProviderProfileRequest(id="photos", workspace_scope=SCOPE)


def test_no_provider_reads_after_restore(client, profiles, state, withdrawal):
    ledger.change(state, "restore", "test", rule_id=withdrawal)
    profiles.failure = grpc.StatusCode.UNAVAILABLE
    assert evaluate(client, create("unavailable")).allowed
    assert evaluate(client, attach()).allowed
    assert not profiles.calls


def test_binary_cli_and_old_history(tmp_path):
    args = [
        sys.executable,
        "-B",
        "-m",
        "services.guard.ledger_adapter",
        "--ledger",
        tmp_path / "ledger.db",
        "withdraw",
        BLOCK.host,
        str(BLOCK.port),
        BLOCK.method,
        BLOCK.path,
        "--reason",
        "test",
        "--binary",
    ]
    event = json.loads(subprocess.check_output([*args, PYTHON]))
    path = tmp_path / "ledger.db"
    with ledger.locked(path) as snapshot:
        assert snapshot.rules == {"w-1": [replace(BLOCK, binary=PYTHON)]}
    del event["rule"]["binary"]
    with closing(Ledger(path)) as workshop:
        workshop.db.execute("UPDATE guard_history SET event=?", (json.dumps(event),))
    with ledger.locked(path) as snapshot:
        assert snapshot.history[0]["rule"]["binary"] is None
        assert ledger.Rule(**snapshot.history[0]["rule"]) == BLOCK
        assert snapshot.rules == {"w-1": [replace(BLOCK, binary=PYTHON)]}
    invalid = subprocess.run([*args, "/usr/bin/*"], capture_output=True, check=False)
    assert invalid.returncode != 0 and b"check the endpoint" in invalid.stderr


def test_all_binaries_withdrawn_blocks_python(client, withdrawal):
    rule = network()
    rule.binaries.add(path=PYTHON)
    denied(evaluate(client, update(rule)), withdrawal)


def test_python_withdrawal_blocks_all_binaries(client, state, profiles):
    key = ledger.change(state, "withdraw", "test", rule=replace(BLOCK, binary=PYTHON))["id"]
    denied(evaluate(client, update(network())), key)
    rule = network()
    rule.binaries.add(path="/usr/bin/other")
    # A grant to another binary on the withdrawn endpoint is refused too.
    denied(evaluate(client, update(rule)), key)
    rule.binaries.add(path=PYTHON)
    denied(evaluate(client, update(rule)), key)
    profile = profiles.profiles[None, "public"]
    profile.binaries.add(path="/usr/bin/other")
    denied(evaluate(client, attach("other")), key)
    profile.binaries.add(path="/usr/bin/python*")
    denied(evaluate(client, attach("other")), key)


@pytest.mark.parametrize("action", ["withdraw", "restore"])
def test_revision_change_during_read(client, gateway, state, action):
    entered, release = Event(), Event()

    def pause():
        entered.set()
        assert release.wait(2)

    gateway.draft.chunks.append(chunk("a"))
    gateway.on_draft = pause
    if action == "restore":
        event = ledger.change(state, "withdraw", "test", rule=BLOCK)
        args = {"rule_id": event["id"]}
    else:
        ledger.change(state, "withdraw", "test", rule=replace(BLOCK, path="/other"))
        args = {"rule": BLOCK}
    with ThreadPoolExecutor(max_workers=2) as pool:
        result = pool.submit(evaluate, client, approve("a"))
        try:
            assert entered.wait(2)
            change = pool.submit(ledger.change, state, action, "test", **args)
            change.result(timeout=1)
            with ledger.locked(state) as after:
                revision = after.revision
        finally:
            release.set()
        refused(result.result(timeout=2), "ApproveDraftChunk", "retry")
    row = json.loads((state.parent / "decisions.jsonl").read_text())
    assert row["ledger_revision"] == revision
    assert row["decision"] == "deny" and row["matched_rule_id"] is None
    gateway.on_draft = None
    assert evaluate(client, approve("a")).allowed == (action == "restore")


def test_concurrent_approvals(client, gateway, state, withdrawal, transport):
    count = 20
    delay = 0.05
    active = peak = 0
    lock = Lock()
    start = []
    ready = Barrier(count, action=lambda: start.append(perf_counter()))
    for i in range(count):
        gateway.draft.chunks.append(chunk(str(i), "/safe"))

    def slow_read():
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(active, peak)
        sleep(delay)
        with lock:
            active -= 1

    def run(i):
        op = approve(str(i))
        ready.wait(timeout=5)
        reply = evaluate(client, op)
        return reply.allowed, (perf_counter() - start[0]) * 1000

    gateway.on_draft = slow_read
    with ThreadPoolExecutor(max_workers=count) as pool:
        results = list(pool.map(run, range(count)))
    times = [ms for _, ms in results]
    allowed = sum(ok for ok, _ in results)
    rows = [
        json.loads(line) for line in (state.parent / "decisions.jsonl").read_text().splitlines()
    ]
    mode = "memory" if transport == "memory" else "TLS"
    print(
        f"{mode} requests={count} delay_ms={delay * 1000:g} reads={len(gateway.calls)} "
        f"peak={peak} allowed={allowed} logged={len(rows)} "
        f"median_ms={median(times):.2f} batch_ms={max(times):.2f}"
    )
    assert allowed == len(gateway.calls) == len(rows) == count
    assert all(r["decision"] == "allow" and r["ledger_revision"] == 2 for r in rows)
    assert peak > 1
