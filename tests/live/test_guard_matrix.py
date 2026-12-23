"""LP08. Exercise the guard on real sandbox writes and pending approvals."""

import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from uuid import uuid4

import grpc
import pytest
import yaml

from services.broker.gateway import GUARD_BINDINGS, GUARD_INIT_LINE
from services.guard.gen import datamodel_pb2 as dm
from services.guard.gen import openshell_pb2 as api
from services.guard.guard import KNOWN_BINDINGS
from services.guard.matching import endpoint_ports
from tests.live.gateway_fixture import (
    ASSET,
    IMAGE,
    PICTURE,
    REPO,
    SCOPE,
    call,
    evidence,
    gateway,
    grant,
    intake,
    restart,
)
from tests.live.test_fresh_process_retry import LOCAL, Picture, attempt
from tests.live.test_guarded_gateway import assert_decision, assert_refusal

pytestmark = pytest.mark.live


def pending(client, name):
    skill = REPO / "openclaw/skills/openshell-request-access/ask_access.py"
    client.gw.upload(name, skill, "/sandbox/ask_access.py")
    result = client.gw.exec(
        name,
        "python3",
        "-B",
        "/sandbox/ask_access.py",
        "--method",
        "GET",
        "--path",
        PICTURE["path"],
        "--wait",
        "0",
    )
    assert result.stdout.strip().endswith("REQUESTED"), "access skill did not file a draft"
    return read_draft(client, name).id


def pending_chunks(client, name):
    query = api.GetDraftPolicyRequest(workspace_scope=SCOPE, sandbox=name, status_filter="pending")
    return client.stub.GetDraftPolicy(query, timeout=10).chunks


def read_draft(client, name):
    (chunk,) = pending_chunks(client, name)
    if not chunk.review_token or not chunk.id:
        pytest.fail("draft has no review handle")
    (ep,) = chunk.proposed_rule.endpoints
    (rule,) = ep.rules
    assert (ep.host, rule.allow.path) == (PICTURE["host"], PICTURE["path"])
    return chunk


def approvals(client, name, draft_id):
    # Read the current draft after withdrawal. Keep its private fields out of tracebacks.
    chunk = read_draft(client, name)
    assert draft_id == chunk.id
    count = 20
    start = threading.Barrier(count, timeout=10)
    path, _ = client.gw.decisions_since
    offset = path.stat().st_size

    def approve(_):
        request = api.ApproveDraftChunkRequest(
            sandbox=name,
            workspace_scope=SCOPE,
            chunk_id=chunk.id,
            review_token=chunk.review_token,
            request_id=str(uuid4()),
        )
        start.wait()
        sent = time.monotonic_ns()
        status, _ = call(client.stub.ApproveDraftChunk, request)
        return dict(
            sent_ns=sent,
            answered_ns=time.monotonic_ns(),
            status=status.name,
            request_id=request.request_id,
        )

    with ThreadPoolExecutor(count) as pool:
        answers = list(pool.map(approve, range(count)))
    client.record("approvals", answers=answers)
    assert len({a["request_id"] for a in answers}) == count
    assert {a["status"] for a in answers} == {"PERMISSION_DENIED"}
    rows = [r for r in client.decisions(offset) if r["binding_id"] == "validate-ApproveDraftChunk"]
    assert len(rows) == len({r["decision_id"] for r in rows}) == count
    assert all(
        r["decision"] == "deny" and r["matched_rule_id"] == f"p-{client.ledger.revision}"
        for r in rows
    )
    client.read(name)


def test_guard_matrix(tmp_path):
    with evidence("test_guard_matrix") as record, gateway(tmp_path, record) as client:
        gw = client.gw
        log = gw.state / "gateway.log"
        (line,) = GUARD_INIT_LINE.findall(log.read_text())
        assert f"bindings={GUARD_BINDINGS} " in line
        assert GUARD_BINDINGS == len(KNOWN_BINDINGS)
        print(f"LP08 bindings={GUARD_BINDINGS}")
        record("bindings", count=GUARD_BINDINGS, line=line)
        client.enable_creation_probe()
        client.ledger.grant(ASSET)
        name = "su-picture"
        first = client.create(name)
        client.allow(name)
        client.create("su-other")
        client.create("su-draft")
        draft = pending(client, "su-draft")
        client.withdraw()
        client.cut(name)
        client.refused(name)
        client.delete(name)
        assert client.create(name) != first
        client.refused(name)
        client.allow("su-other", "/p/other")
        client.read("su-other")
        approvals(client, "su-draft", draft)

        decisions, _ = gw.decisions_since
        gw._terminate(gw._guard)
        try:
            assert not gw.guard_alive()
            before = decisions.read_bytes()
            for path in (PICTURE["path"], "/p/ordinary"):
                offset = log.stat().st_size
                status = client.write(name, path)
                assert status == grpc.StatusCode.PERMISSION_DENIED
                client.read(name, PICTURE | {"path": path})
                assert_refusal(gw.state, offset, status, None)
            assert_decision(decisions, before, None)
        finally:
            restart(gw)


def write_checked(client, request, *, denied):
    """Require the gateway answer and a fresh decision for this exact binding."""
    method = request.DESCRIPTOR.name.removesuffix("Request")
    path, _ = client.gw.decisions_since
    offset = path.stat().st_size
    status, reply = call(getattr(client.stub, method), request)
    client.record(method, status=status.name)
    (row,) = [r for r in client.decisions(offset) if r["binding_id"] == f"validate-{method}"]
    assert row["decision_id"] and row["phase"] == "validate"
    if denied:
        assert status == grpc.StatusCode.PERMISSION_DENIED
        assert row["decision"] == "deny" and row["matched_rule_id"] == f"p-{client.ledger.revision}"
    else:
        assert status == grpc.StatusCode.OK
        assert row["decision"] == "allow" and row["matched_rule_id"] is None
    return reply


def refused_creation(client, name, policy, providers=()):
    client.names.add(name)
    request = api.CreateSandboxRequest(name=name, workspace_scope=SCOPE)
    request.spec.template.image = IMAGE
    request.spec.policy.CopyFrom(policy)
    request.spec.providers.extend(providers)
    write_checked(client, request, denied=True)
    query = api.GetSandboxRequest(name=name, workspace_scope=SCOPE)
    assert call(client.stub.GetSandbox, query)[0] == grpc.StatusCode.NOT_FOUND


# Use the runner's two listeners so the background can still answer after withdrawal.
BACKGROUND = LOCAL | {"port": 8093}


@contextmanager
def origins(tmp_path):
    with (
        intake(Picture(tmp_path), LOCAL["port"]) as picture,
        intake(Picture(tmp_path), BACKGROUND["port"]) as background,
    ):
        yield picture, background


def fetch_both(client, name, servers, *, picture_allowed, background_allowed):
    picture, background = servers
    before = picture.hits, background.hits
    attempt(client, name, "Allowed" if picture_allowed else "Denied")
    url = f"http://{BACKGROUND['host']}:{BACKGROUND['port']}{BACKGROUND['path']}"
    result = client.gw.exec(name, "/usr/bin/python3.12", "/sandbox/fetch_probe.py", url)
    assert result.returncode == 0
    assert (f"{url} STATUS 200" in result.stdout) == background_allowed
    hits = picture.hits - before[0], background.hits - before[1]
    client.record("fetches", sandbox=name, picture_hits=hits[0], background_hits=hits[1])
    assert hits == (int(picture_allowed), int(background_allowed))


def advisor_refusal(client, offset):
    # The supervisor submits a denial summary on its own schedule.
    for _ in range(60):
        rows = [
            row
            for row in client.decisions(offset)
            if row["binding_id"] == "validate-SubmitPolicyAnalysis" and row["decision"] == "deny"
        ]
        if rows:
            assert all(row["matched_rule_id"] == f"p-{client.ledger.revision}" for row in rows)
            client.record("advisor_refused", decision=rows[0]["decision_id"])
            return
        time.sleep(0.5)
    pytest.fail("No matching refusal of the supervisor's proposal")


def test_withdrawal_fetches(tmp_path):
    with (
        evidence("test_withdrawal_fetches") as record,
        gateway(tmp_path, record) as client,
        origins(tmp_path) as servers,
    ):
        name = "su-fetch"
        policy = yaml.safe_load((REPO / "policy/smoke.yaml").read_text())
        rules = policy["network_policies"]
        template = rules.pop("smoke_allowed")
        for key, route in (("picture", LOCAL), ("background", BACKGROUND)):
            rule = deepcopy(template)
            rule["name"] = key
            (ep,) = rule["endpoints"]
            ep.update(host=route["host"], port=route["port"])
            ep["rules"][0]["allow"]["path"] = route["path"]
            rules[key] = rule
        both, cut = tmp_path / "both.yaml", tmp_path / "background.yaml"
        both.write_text(yaml.safe_dump(policy))
        rules.pop("picture")
        cut.write_text(yaml.safe_dump(policy))
        client.enable_creation_probe()
        client.create(name, both)
        original = client.read(name, LOCAL, present=True)
        client.gw.upload(name, REPO / "tests/e2e/fetch_probe.py", "/sandbox/fetch_probe.py")
        fetch_both(client, name, servers, picture_allowed=True, background_allowed=True)

        client.ledger.grant(ASSET)
        receipt = client.withdraw(LOCAL)
        version = client.policies.push(name, cut)
        assert version > original.version
        client.read(name, LOCAL, floor=version)
        refused_creation(client, "su-new", original.policy)
        assert client.policies.push(name, cut) == version
        assert name in client.policies.unchanged
        path, _ = client.gw.decisions_since
        offset = path.stat().st_size
        fetch_both(client, name, servers, picture_allowed=False, background_allowed=True)
        advisor_refusal(client, offset)
        if pending_chunks(client, name):
            pytest.fail("A refused advisor proposal left a pending draft")

        client.ledger.restore(ASSET, receipt.revision)
        restored = client.policies.push(name, both)
        assert restored > version
        client.read(name, LOCAL, present=True, floor=restored)
        fetch_both(client, name, servers, picture_allowed=True, background_allowed=True)


def advisor_drafts(client, name, ports):
    for _ in range(60):
        drafts = {}
        for chunk in pending_chunks(client, name):
            (ep,) = chunk.proposed_rule.endpoints
            (port,) = endpoint_ports(ep)
            assert ep.host == LOCAL["host"] and port not in drafts
            if not chunk.id or not chunk.review_token or chunk.application_error:
                pytest.fail("Advisor draft is not ready for review")
            assert not ep.rules and not ep.path, "Expected a broad advisor proposal"
            drafts[port] = chunk
        if set(drafts) == ports:
            assert len({chunk.id for chunk in drafts.values()}) == len(ports)
            return drafts
        time.sleep(0.5)
    pytest.fail("Expected advisor drafts for the requested ports")


def test_advisor_approvals(tmp_path):
    with (
        evidence("test_advisor_approvals") as record,
        gateway(tmp_path, record) as client,
        origins(tmp_path) as servers,
    ):
        name = "su-advisor"
        client.enable_creation_probe()
        client.ledger.grant(ASSET)
        receipt = client.withdraw(LOCAL)
        client.create(name)
        client.gw.upload(name, REPO / "tests/e2e/fetch_probe.py", "/sandbox/fetch_probe.py")
        client.ledger.restore(ASSET, receipt.revision)
        fetch_both(client, name, servers, picture_allowed=False, background_allowed=False)
        photo, other = LOCAL["port"], BACKGROUND["port"]
        drafts = advisor_drafts(client, name, {photo, other})
        client.withdraw(LOCAL)
        scope = dict(workspace_scope=SCOPE, sandbox=name)
        batch = api.ApproveAllDraftChunksRequest(**scope, include_security_flagged=True)
        for chunk in (drafts[other], drafts[photo]):
            batch.approvals.add(chunk_id=chunk.id, review_token=chunk.review_token)
        write_checked(client, batch, denied=True)
        client.read(name, LOCAL)
        client.read(name, BACKGROUND)

        def approve(chunk, *, denied):
            request = api.ApproveDraftChunkRequest(
                **scope, chunk_id=chunk.id, review_token=chunk.review_token
            )
            return write_checked(client, request, denied=denied)

        accepted = approve(drafts[other], denied=False)
        assert accepted.policy_version > 0
        # Approval changes the candidate policy and therefore the remaining review token.
        remaining = advisor_drafts(client, name, {photo})[photo]
        assert remaining.id == drafts[photo].id
        approve(remaining, denied=True)
        client.read(name, LOCAL, floor=accepted.policy_version)
        status = api.GetSandboxPolicyStatusRequest(**scope, version=accepted.policy_version)
        for _ in range(60):
            got = client.stub.GetSandboxPolicyStatus(status, timeout=10)
            if got.active_version == accepted.policy_version:
                break
            time.sleep(0.5)
        else:
            pytest.fail("Background grant did not load")
        path, _ = client.gw.decisions_since
        offset = path.stat().st_size
        fetch_both(client, name, servers, picture_allowed=False, background_allowed=True)
        advisor_refusal(client, offset)
        assert [c.id for c in pending_chunks(client, name)] == [remaining.id]


READ_KEY = "PICTURE_READ_KEY"


def profile_item(profile_id, path):
    rule = grant("su-provider", path).merge_operations[0].add_rule.rule
    item = api.ProviderProfileImportItem()
    profile = item.profile
    profile.id = profile_id
    profile.display_name = "Drawing fixture"
    profile.category = api.PROVIDER_PROFILE_CATEGORY_DATA
    profile.endpoints.extend(rule.endpoints)
    profile.binaries.extend(rule.binaries)
    profile.credentials.add(
        name="read_key",
        env_vars=[READ_KEY],
        required=True,
        auth_style="bearer",
        header_name="authorization",
    )
    return item


def reader(name, profile_id):
    # Only the private test gateway sees this disposable value.
    return dm.Provider(
        metadata={"name": name, "workspace": SCOPE.workspace},
        type=profile_id,
        profile_workspace=SCOPE.workspace,
        credentials={READ_KEY: secrets.token_hex(16)},
    )


def test_provider_routes(tmp_path):
    with evidence("test_provider_routes") as record, gateway(tmp_path, record) as client:
        name = "su-provider"
        client.enable_creation_probe()
        client.ledger.grant(ASSET)
        client.create(name)
        base = client.read(name).policy

        def install(item):
            request = api.ImportProviderProfilesRequest(workspace_scope=SCOPE, profiles=[item])
            assert write_checked(client, request, denied=False).imported
            query = api.GetProviderProfileRequest(workspace_scope=SCOPE, id=item.profile.id)
            stored = client.stub.GetProviderProfile(query, timeout=10).profile
            assert stored.resource_version and stored.endpoints == item.profile.endpoints
            return stored

        def create(instance, profile_id, *, denied=False):
            request = api.CreateProviderRequest(
                workspace_scope=SCOPE, provider=reader(instance, profile_id)
            )
            write_checked(client, request, denied=denied)
            query = api.GetProviderRequest(workspace_scope=SCOPE, name=instance)
            status, got = call(client.stub.GetProvider, query)
            if denied:
                assert status == grpc.StatusCode.NOT_FOUND
            else:
                assert status == grpc.StatusCode.OK
                assert got.provider.type == profile_id
                assert got.provider.profile_workspace == SCOPE.workspace

        install(profile_item("snowman", PICTURE["path"]))
        create("album", "snowman")
        client.withdraw()
        safe = install(profile_item("background", "/p/other"))
        create("scenery", safe.id)

        blocked = profile_item("another", PICTURE["path"])
        request = api.ImportProviderProfilesRequest(workspace_scope=SCOPE, profiles=[blocked])
        write_checked(client, request, denied=True)
        query = api.GetProviderProfileRequest(workspace_scope=SCOPE, id=blocked.profile.id)
        assert call(client.stub.GetProviderProfile, query)[0] == grpc.StatusCode.NOT_FOUND
        update = api.UpdateProviderProfilesRequest(
            workspace_scope=SCOPE,
            id=safe.id,
            profile=profile_item(safe.id, PICTURE["path"]),
            expected_resource_version=safe.resource_version,
        )
        write_checked(client, update, denied=True)
        query = api.GetProviderProfileRequest(workspace_scope=SCOPE, id=safe.id)
        assert client.stub.GetProviderProfile(query, timeout=10).profile == safe

        create("another-reader", "snowman", denied=True)
        change = api.UpdateProviderRequest(
            workspace_scope=SCOPE, provider=reader("album", "snowman")
        )
        write_checked(client, change, denied=True)
        key = dict(workspace_scope=SCOPE, provider="album", credential_key=READ_KEY)
        configure = api.ConfigureProviderRefreshRequest(
            **key, strategy=api.PROVIDER_CREDENTIAL_REFRESH_STRATEGY_EXTERNAL
        )
        write_checked(client, configure, denied=True)
        write_checked(client, api.RotateProviderCredentialRequest(**key), denied=True)
        write_checked(client, api.DeleteProviderRefreshRequest(**key), denied=True)
        refused_creation(client, "su-bound", base, ["album"])
        attach = api.AttachSandboxProviderRequest(
            workspace_scope=SCOPE, sandbox=name, provider="album"
        )
        write_checked(client, attach, denied=True)
        client.read(name)
        attach.provider = "scenery"
        write_checked(client, attach, denied=False)
        sandbox = api.GetSandboxRequest(workspace_scope=SCOPE, name=name)
        stored = client.stub.GetSandbox(sandbox, timeout=10).sandbox
        assert list(stored.spec.providers) == ["scenery"]
