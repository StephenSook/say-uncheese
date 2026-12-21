"""LP08. Exercise the guard on real sandbox writes and pending approvals."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import grpc
import pytest

from services.broker.gateway import GUARD_BINDINGS, GUARD_INIT_LINE
from services.guard.gen import openshell_pb2 as api
from services.guard.guard import KNOWN_BINDINGS
from tests.live.gateway_fixture import (
    ASSET,
    PICTURE,
    REPO,
    SCOPE,
    call,
    evidence,
    gateway,
    restart,
)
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


def read_draft(client, name):
    query = api.GetDraftPolicyRequest(workspace_scope=SCOPE, sandbox=name, status_filter="pending")
    (chunk,) = client.stub.GetDraftPolicy(query, timeout=10).chunks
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
