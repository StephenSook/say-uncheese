"""Exercise the CLI and urllib without a listening socket. All events are synthetic."""

import io
import json
import os
import re
import runpy
import sys
import time
from datetime import UTC, datetime
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace

import pytest

SKILL = Path(__file__).resolve().parents[2] / "openclaw/skills/openshell-request-access"
SCRIPT = SKILL / "ask_access.py"
URL = "https://images.example/items?q=abc"
BINARY = os.path.realpath(sys.executable)
ACCEPT = {
    "status": "submitted",
    "accepted_chunks": 1,
    "rejected_chunks": 0,
    "accepted_chunk_ids": ["c1"],
    "rejection_reasons": [],
}
LOADED = {
    "chunk_id": "c1",
    "status": "approved",
    "policy_reloaded": True,
    "candidate_effective_policy_hash": "abc",
    "review_token": "hidden",
}
PENDING = {"chunk_id": "c1", "status": "pending", "timed_out": True}
WAIT = "/v1/proposals/c1/wait?timeout="
DENIALS = "/v1/denials?last=10"
NET = "NET:OPEN [MED] DENIED /bin/other(12) -> images.example:443"
HTTP = "HTTP:GET [MED] DENIED GET https://images.example/items [reason:L7]"
OLD = "[90] " + NET
LOG = f"""{OLD}
[95] Flushed denial analysis to gateway proposals=1
[100] CONFIG:APPROVED chunk:c1 [chunk_id:c1]
[110] CONFIG:LOADED Policy reloaded successfully [policy_hash:abc]
"""
ALLOWED = f"[121] HTTP:GET [INFO] ALLOWED GET {URL} [engine:l7]\n"
DRAFT = """Chunk: other
Status: pending
Endpoints: images.example:443 [L4, no HTTP method/path filter]
"""
WORDS = {
    "APPROVED_LIVE",
    "REQUESTED",
    "DENIED",
    "TIMEOUT",
    "REFUSED_LOCAL",
    "ERROR",
    "REFUSED_DRAFT",
    "CHECKED",
}


class Picture(io.BytesIO):
    reason = "picture"
    length = None

    def __init__(self, status, content, headers):
        super().__init__(content)
        self.status = status
        self.headers = headers

    def close(self):
        self.tell_before_close = self.tell()
        super().close()

    def read(self, *args):
        pytest.fail("attempted to read the picture response")


@pytest.fixture
def server(monkeypatch, tmp_path):
    log = tmp_path / "sandbox.log"
    log.write_text(LOG)
    rules = tmp_path / "rules.txt"
    rules.write_text(DRAFT)
    state = SimpleNamespace(
        calls=[],
        replies=[(202, ACCEPT), (200, LOADED)],
        log=log,
        rules=rules,
        retry=["--retry-url", URL],
        pictures=[],
        response_headers={},
        later_snapshot=None,
    )

    def request(conn, method, path, body, headers, **kwargs):
        assert conn.host in {"policy.local", "images.example"}
        state.calls.append((method, path, headers, body, conn.host))
        assert state.replies, "unexpected request"
        status, data = state.replies.pop(0)
        if path.startswith(WAIT) and state.later_snapshot:
            state.rules.write_text(state.later_snapshot)
        if isinstance(data, Exception):
            raise data
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        if conn.host == "images.example":
            conn.reply = Picture(status, raw, state.response_headers)
            state.pictures.append(conn.reply)
        else:
            conn.reply = io.BytesIO(raw)
            conn.reply.status = status
            conn.reply.reason = "policy"

    monkeypatch.setenv("no_proxy", "*")
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setattr(HTTPConnection, "request", request)
    monkeypatch.setattr(HTTPConnection, "getresponse", lambda conn: conn.reply)
    monkeypatch.setattr(time, "time", lambda: 120)
    return state


@pytest.fixture
def run(server, monkeypatch, capsys):
    def invoke(*extra, omit=(), **changes):
        fields = dict(
            host="images.example",
            method="GET",
            path="/items",
            intent="Get the picture",
            binary=sys.executable,
            log_file=server.log,
        )
        fields.update(changes)
        args = [str(SCRIPT)]
        for name, value in fields.items():
            if name not in omit:
                args.extend(["--" + name.replace("_", "-"), str(value)])
        monkeypatch.setattr(sys, "argv", [*args, *map(str, extra)])
        with pytest.raises(SystemExit) as result:
            runpy.run_path(str(SCRIPT), run_name="__main__")
        out, err = capsys.readouterr()
        assert not err
        assert "hidden" not in out and "never echo" not in out
        assert all(p.closed and p.tell_before_close == 0 for p in server.pictures)
        lines = out.splitlines()
        assert lines[-1] in WORDS
        assert sum(line in WORDS for line in lines) == 1
        assert (result.value.code == 0) == (lines[-1] in {"APPROVED_LIVE", "CHECKED"})
        server.output = out
        return lines[-1]

    return invoke


def rule(server):
    return json.loads(server.calls[0][3])["operations"][0]["addRule"]["rule"]


def test_skill_retry_and_wire_format(run, server):
    server.replies.append((200, b"never echo"))
    assert (
        run(*server.retry, "--header", "User-Agent: example", "--header", "Accept: image/jpeg")
        == "APPROVED_LIVE"
    )
    post, wait, retry = server.calls
    assert post[:2] == ("POST", "/v1/proposals")
    assert post[2]["Content-Type"] == "application/json"
    assert wait[:2] == ("GET", WAIT + "300")
    assert retry[:2] == ("GET", "/items?q=abc")
    for request in (post, wait):
        assert request[4] == "policy.local"
        assert request[2]["Accept"] == "application/json"
        assert request[2]["User-Agent"] != "example"
    assert retry[2]["Accept"] == "image/jpeg"
    assert retry[2]["User-Agent"] == "example"
    assert retry[3] is None
    proposal = json.loads(post[3])
    name = proposal["operations"][0]["addRule"]["ruleName"]
    assert re.fullmatch("[a-z][a-z0-9_]*", name)
    endpoint = {
        "host": "images.example",
        "port": 443,
        "protocol": "rest",
        "enforcement": "enforce",
        "rules": [{"allow": {"method": "GET", "path": "/items"}}],
    }
    expected = {"name": name, "endpoints": [endpoint], "binaries": [{"path": BINARY}]}
    assert proposal == {
        "intent_summary": "Get the picture",
        "operations": [{"addRule": {"ruleName": name, "rule": expected}}],
    }


@pytest.mark.parametrize("source", ["UPSTREAM", "OPENSHELL"])
def test_retry_source_and_default_agent_on_wire(run, server, source):
    if source == "UPSTREAM":
        server.log.write_text(LOG + ALLOWED)
    fresh = [] if source == "UPSTREAM" else ["[121] " + HTTP]
    server.replies.extend([(403, b"never echo"), (200, {"denials": [OLD, *fresh]})])
    assert run(*server.retry) == "ERROR"
    assert server.calls[2][2]["User-Agent"] == "openshell-request-access/1"
    assert f"source={source}" in server.output and "Binary hint" not in server.output


def test_symlink_and_default_port(run, server, tmp_path):
    binary = tmp_path / "worker"
    binary.touch(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(binary)
    assert run(binary=link) == "APPROVED_LIVE"
    assert rule(server)["binaries"] == [{"path": str(binary.resolve())}]
    assert rule(server)["endpoints"][0]["port"] == 443


@pytest.mark.parametrize("method", ["HEAD", "POST", "PUT", "PATCH", "DELETE"])
def test_refuse_non_get(run, server, method):
    assert run(*server.retry, method=method) == "REFUSED_LOCAL"
    assert "--method" in server.output and "GET" in server.output and not server.calls


def test_reload_then_one_retry(run, server):
    server.replies.extend([(200, LOADED), (204, b"")])
    server.replies[1] = (200, dict(LOADED, policy_reloaded=False))
    assert run(*server.retry) == "APPROVED_LIVE"
    assert [c[:2] for c in server.calls[1:]] == [
        ("GET", WAIT + "300"),
        ("GET", WAIT + "30"),
        ("GET", "/items?q=abc"),
    ]


def test_reload_never_observed(run, server):
    server.replies[1:] = [(200, dict(LOADED, policy_reloaded=False))] * 2
    assert run(*server.retry) == "ERROR"
    assert "not reloaded" in server.output
    assert [c[1] for c in server.calls[1:]] == [WAIT + "300", WAIT + "30"]


def test_rejected_and_secrets(run, server):
    server.replies[1] = (
        200,
        {
            "status": "rejected",
            "chunk_id": "c1",
            "review_token": "hidden",
            "rejection_reason": "Too broad\nhidden Bearer never echo",
        },
    )
    assert run(*server.retry) == "DENIED"
    assert len(server.calls) == 2


def test_submit_rejected(run, server):
    server.replies = [
        (
            202,
            dict(
                ACCEPT,
                accepted_chunks=0,
                rejected_chunks=1,
                accepted_chunk_ids=[],
                rejection_reasons=["never echo"],
            ),
        )
    ]
    assert run() == "DENIED"
    assert len(server.calls) == 1


def test_pending_deadline(run, server):
    server.replies[1:] = [(200, PENDING)] * 20
    assert run(*server.retry, wait=1) == "TIMEOUT"
    assert len(server.calls) >= 2
    assert all(c[1] == WAIT + "1" for c in server.calls[1:])


def test_pending_then_loaded(run, server):
    server.replies.insert(1, (200, PENDING))
    assert run(wait=301) == "APPROVED_LIVE"
    assert len(server.calls) == 3
    assert server.calls[1][1] == WAIT + "300"


def test_bad_request(run, server):
    server.replies = [(400, {"detail": "never echo", "review_token": "hidden"})]
    assert run() == "ERROR"
    assert "policy HTTP 400" in server.output and len(server.calls) == 1


@pytest.mark.parametrize(
    "state",
    [
        dict(LOADED, chunk_id="other"),
        dict(LOADED, policy_reloaded="false"),
        {},
        b"invalid json",
        {"status": "pending"},
        {"status": "approved"},
        dict(LOADED, chunk_id=None),
    ],
)
def test_invalid_wait_never_retries(run, server, state):
    server.replies[1] = (200, state)
    assert run(*server.retry) == "ERROR"
    assert len(server.calls) == 2


@pytest.mark.parametrize("status", [302, 403])
def test_denial_after_http_failure(run, server, status):
    server.response_headers = {"Location": "https://other.example/"}
    server.replies.extend(
        [
            (status, b"never echo"),
            (
                200,
                {
                    "denials": [
                        "[121] " + NET.replace("images", "notimages"),
                        "[121] " + NET.replace("443", "4431"),
                        "[121] " + NET + " Authorization: Bearer never echo",
                    ]
                },
            ),
        ]
    )
    assert run(*server.retry) == "ERROR"
    assert [c[1] for c in server.calls[2:]] == ["/items?q=abc", DENIALS]
    assert "Binary hint" in server.output and "notimages" not in server.output


def test_l7_denial_matches_method_and_path(run, server):
    server.replies.extend(
        [
            (403, b""),
            (
                200,
                {
                    "denials": [
                        "[122] " + HTTP.replace("GET", "POST"),
                        "[122] " + HTTP.replace("/items", "/other"),
                        "[121] " + HTTP,
                    ]
                },
            ),
        ]
    )
    assert run(*server.retry) == "ERROR"
    assert "source=OPENSHELL" in server.output and "denial_time=121" in server.output


@pytest.mark.parametrize(
    "flag,value",
    [
        ("host", value)
        for value in (
            "",
            "*",
            "*.example.com",
            "bad host",
            "-bad",
            "a..b",
            "bad_",
            "https://a.org",
            "host:443",
            "x/y",
            "a" * 64,
            "127.0.0.1",
            "127.1",
            "0x7f000001",
            "169.254.169.254",
            "fe80::1",
            "[::1]",
            "METADATA.GOOGLE.INTERNAL",
            "metadata.google.internal.",
            "metadata",
            "metadata.goog",
            "instance-data.ec2.internal",
            "xé.test",
            ".".join(["a" * 63] * 4),
        )
    ]
    + [
        ("port", "0"),
        ("port", "65536"),
        ("port", "abc"),
        ("port", "-1"),
        ("method", "TRACE"),
        ("method", "*"),
        ("method", "get"),
        ("path", "items"),
        ("path", "/**"),
        ("path", "/items?q=secret"),
        ("path", "/x#fragment"),
        ("intent", ""),
        ("intent", "   "),
        ("binary", "python"),
        ("binary", "/bin/*"),
        ("wait", "-1"),
        ("wait", "x"),
        ("header", "malformed"),
        ("header", "Host: other"),
        ("header", "X: a\nB: b"),
        ("retry-url", "file:///etc/passwd"),
        ("retry-url", "https://other.org/items"),
        ("retry-url", "https://images.example/other"),
        ("retry-url", "https://images.example:9999/items"),
        ("retry-url", "https://user@images.example/items"),
        ("binary", "/"),
        ("policy-base", "http://127.0.0.1/api"),
        ("retry-url", "http://images.example:99999/items"),
        ("header", "Content-Length: 1"),
    ],
)
def test_refused_without_sending(run, server, flag, value):
    assert run(**{flag.replace("-", "_"): value}) == "REFUSED_LOCAL"
    assert "--" + flag in server.output and not server.calls


def test_missing_intent(run, server):
    assert run(omit=("intent",)) == "REFUSED_LOCAL"
    assert "--intent" in server.output and not server.calls


@pytest.mark.parametrize("available", [True, False])
def test_permission_denied(run, server, available):
    server.replies.append((0, PermissionError(13, "never echo")))
    server.replies.append((200, {"denials": ["[121] " + NET]}) if available else (503, {}))
    assert run(*server.retry) == "ERROR"
    assert "PermissionError errno=13" in server.output
    assert ("Binary hint" if available else "Denial lookup failed") in server.output
    assert [c[1] for c in server.calls] == ["/v1/proposals", WAIT + "300", "/items?q=abc", DENIALS]


@pytest.mark.parametrize(
    "reply",
    [
        dict(ACCEPT, accepted_chunk_ids=[]),
        dict(ACCEPT, accepted_chunk_ids=["a", "b"]),
        dict(ACCEPT, accepted_chunk_ids=["../bad"]),
        dict(ACCEPT, rejected_chunks=1),
    ],
)
def test_invalid_submission(run, server, reply):
    server.replies = [(202, reply)]
    assert run(*server.retry) == "ERROR"
    assert "expected one accepted chunk" in server.output and len(server.calls) == 1


def test_zero_wait(run, server):
    assert run(*server.retry, wait=0) == "REQUESTED"
    assert "chunk=c1" in server.output and len(server.calls) == 1


def test_oversize(run, server):
    assert run(intent="a" * 65536) == "REFUSED_LOCAL"
    assert "64 KiB" in server.output and not server.calls


def test_incomplete_picture_is_never_consumed(run, server):
    server.response_headers = {"Content-Length": "100"}
    server.replies.append((200, b"truncated"))
    assert run(*server.retry) == "APPROVED_LIVE"
    assert "retry_status=200" in server.output and "retry_bytes" not in server.output


def test_rule_names_are_stable_and_path_specific(run, server):
    names = []
    for path in ("/a-b", "/a_b", "/a-b"):
        assert run(path=path, wait=0) == "REQUESTED"
        names.append(json.loads(server.calls[-1][3])["operations"][0]["addRule"]["ruleName"])
        server.replies = [(202, ACCEPT)]
    assert names[0] == names[2] and names[0] != names[1]


@pytest.fixture
def replay(run, server):
    def invoke(*options, body=b"Forbidden", denials=(OLD,), log=LOG, candidate="abc", **fields):
        server.log.write_text(log)
        server.replies[1] = (200, dict(LOADED, candidate_effective_policy_hash=candidate))
        server.replies.extend([(403, body), (200, {"denials": denials})])
        assert run(*server.retry, *options, **fields) == "ERROR"
        assert [r[0] for r in server.calls] == ["POST", "GET", "GET", "GET"]
        assert server.calls[2][1] == "/items?q=abc"
        assert rule(server)["binaries"] == [{"path": BINARY}]
        return server.output

    return invoke


@pytest.mark.parametrize(
    "body",
    [
        b"Forbidden",
        b"policy_denied",
        {"error": "policy_denied", "layer": "app"},
        {"message": "policy_denied", "layer": "l7"},
    ],
)
def test_upstream_and_default_header(replay, server, body):
    out = replay(body=body, log=LOG + ALLOWED)
    assert "source=UPSTREAM" in out and "Binary hint" not in out
    assert "draft signal" not in out
    assert server.calls[2][2]["User-Agent"] == "openshell-request-access/1"


def test_policy_denial_and_header_replay(replay, server):
    out = replay(
        "--header",
        "User-Agent: first",
        "--header",
        "user-AGENT: card/1",
        "--header",
        "Accept: image/jpeg",
        denials=["[121] " + HTTP],
        body={"error": "policy_denied", "layer": "l7", "detail": "never echo"},
    )
    assert "source=OPENSHELL" in out and "UPSTREAM" not in out
    assert server.calls[2][2]["User-Agent"] == "card/1"
    assert server.calls[2][2]["Accept"] == "image/jpeg"
    assert all(server.calls[i][2]["Accept"] == "application/json" for i in (0, 1, 3))


def test_connect_and_reload_boundary(replay):
    out = replay(
        body=OSError("Tunnel connection failed: 403 Forbidden"),
        denials=[OLD, "[110] " + NET, NET, "[111] " + NET],
    )
    assert "CONNECT" in out and "source=OPENSHELL" in out
    assert "denial_time=111" in out and "Binary hint" in out


@pytest.mark.parametrize("candidate,match", [("abc", True), ("different", False), ("", True)])
def test_shorthand_time_and_no_matching_revision(replay, candidate, match):
    stamp = datetime.fromtimestamp(120, UTC).isoformat().replace("+00:00", "Z")
    out = replay(
        body=PermissionError(13, "blocked"), denials=[stamp + " OCSF " + NET], candidate=candidate
    )
    assert ("denial_time=120" in out) == match


def test_no_stale_binary_hint_on_upstream_failure(replay):
    out = replay(denials=["[119] " + NET], log=LOG + ALLOWED)
    assert "source=UPSTREAM" in out and "Binary hint" not in out


def test_foreign_broad_draft_and_rejected_history(run, server):
    assert run(rules_file=server.rules) == "REFUSED_LOCAL"
    assert not server.calls and "Broader draft" in server.output
    server.rules.write_text(DRAFT.replace("pending", "rejected"))
    assert run(rules_file=server.rules) == "APPROVED_LIVE"


def test_own_or_unrelated_draft_ignored(run, server):
    server.rules.write_text(DRAFT.replace("images.example", "other.images.example"))
    assert run(rules_file=server.rules) == "APPROVED_LIVE"
    assert "Broader draft" not in server.output


def test_new_flush_warns_without_claiming_scope(replay):
    out = replay(
        log=LOG + "[121] Flushed denial analysis to gateway proposals=1\n",
        body=PermissionError(13, "blocked"),
    )
    assert "draft signal" in out and "Broader draft" not in out


def test_late_draft_offline_no_calls(run, server):
    assert (
        run("--check-drafts", rules_file=server.rules, omit=("intent", "binary")) == "REFUSED_DRAFT"
    )
    assert "Broader draft" in server.output and "no HTTP filter" in server.output
    assert not server.calls


def test_wider_method_and_path(run, server):
    server.rules.write_text(DRAFT.replace("L4, no HTTP method/path filter", "L7 rest, allow * /**"))
    assert run(rules_file=server.rules) == "REFUSED_LOCAL"
    assert "Broader draft" in server.output and not server.calls


def test_missing_files_use_wait_time_and_preserve_error(replay, server):
    out = replay(
        log_file=server.log.parent / "missing",
        body=PermissionError(13, "blocked"),
        denials=[OLD, "[121] " + NET],
    )
    assert "denial_time=121" in out and "PermissionError errno=13" in out


@pytest.mark.parametrize("body", [b"", b"x" * 65537], ids=["empty", "large"])
def test_ambiguous_403(replay, body):
    out = replay(body=body)
    assert "source=UNKNOWN" in out and "retry_bytes" not in out


def test_connect_denial(replay):
    out = replay(body={"error": "policy_denied", "layer": "connect"}, denials=["[122] " + NET])
    assert "source=OPENSHELL" in out and "UPSTREAM" not in out


@pytest.mark.parametrize(
    "field", ["host", "port", "method", "path", "binary", "retry-url", "intent"]
)
def test_duplicate_scope(run, server, field):
    assert run(*server.retry, "--" + field + "=other", port=443) == "REFUSED_LOCAL"
    assert "--" + field in server.output and "one" in server.output and not server.calls


@pytest.mark.parametrize(
    "path",
    ["/a/*", "/a/**", "/a?", "/a[0]", "/{a,b}", "/a%2a", "/a,/b", "//other/a", "/a/../b", "/a\\b"],
)
def test_exact_path(run, server, path):
    assert run(path=path) == "REFUSED_LOCAL"
    assert "--path" in server.output and not server.calls


def test_binary_required(run, server):
    assert run(omit=("binary",)) == "REFUSED_LOCAL"
    assert "--binary" in server.output and not server.calls


@pytest.mark.parametrize("kind", ["missing", "directory", "plain"])
def test_require_executable(run, server, tmp_path, kind):
    worker = tmp_path / "worker"
    if kind == "directory":
        worker.mkdir()
    elif kind == "plain":
        worker.touch(mode=0o600)
    assert run(binary=worker) == "REFUSED_LOCAL"
    assert "--binary" in server.output and not server.calls


@pytest.mark.parametrize(
    "args,field",
    [
        (["--approval", "hidden"], "approval"),
        (["--approved=true"], "approved"),
        (["--token=hidden"], "token"),
        (["--review-id", "hidden"], "review-id"),
        (["--review_token", "hidden"], "review_token"),
        (["--reviewId=hidden"], "reviewId"),
        (["--header", "Authorization: Bearer hidden"], "Authorization"),
        (["--header", "Cookie: hidden"], "Cookie"),
        (["--header", "X-Review-Id: hidden"], "X-Review-Id"),
        (["--header", "X-Access-Token: hidden"], "X-Access-Token"),
        (["--header", "X-Approval: hidden"], "X-Approval"),
        (["--header", "X-Note: review_id=hidden"], "review_id"),
        (["--retry-url", URL + "&access_token=hidden"], "access_token"),
        (["--retry-url", URL + "&review%5Fid=hidden"], "review_id"),
        (["--check-chunk", "hidden"], "check-chunk"),
        (["--header", "X-Api-Key: hidden"], "X-Api-Key"),
    ],
)
def test_no_agent_attestation(run, server, args, field):
    assert run(*args) == "REFUSED_LOCAL"
    assert field in server.output and not server.calls


@pytest.mark.parametrize(
    "value,field",
    [
        ('{"approval":true}', "approval"),
        ("Load image reviewId=hidden", "reviewId"),
        ("token: hidden", "token"),
        ("approved by human", "approved"),
        ("Bearer hidden", "Bearer"),
        ("review id: hidden", "review id"),
    ],
)
def test_no_inline_attestation(run, server, value, field):
    assert run(intent=value) == "REFUSED_LOCAL"
    assert field in server.output and not server.calls


@pytest.mark.parametrize("status", [200, 206, 302, 403, 404, 500])
def test_close_without_read(run, server, status):
    server.replies.append((status, b"never echo"))
    if status >= 300:
        server.replies.append((200, {"denials": []}))
    assert run(*server.retry) == ("APPROVED_LIVE" if status < 300 else "ERROR")
    assert len(server.pictures) == 1
    assert f"retry_status={status}" in server.output and "retry_bytes" not in server.output


def test_stale_or_unrelated_403_denials(replay):
    out = replay(
        denials=[
            OLD,
            NET,
            "[110] " + HTTP,
            "[122] " + HTTP.replace("GET", "POST"),
            "[122] " + NET.replace("443", "4431"),
            "[123] " + HTTP.replace("/items", "/x"),
        ]
    )
    assert "source=UNKNOWN" in out and "denial_time" not in out


def test_no_prior_hash_before_approval(replay):
    out = replay(
        log="[80] CONFIG:LOADED [hash:abc]\n[100] CONFIG:APPROVED chunk:c1 [chunk_id:c1]\n",
        denials=[OLD],
    )
    assert "source=UNKNOWN" in out


def test_offline_exact_scope(run, server):
    server.rules.write_text(
        DRAFT.replace("L4, no HTTP method/path filter", "L7 rest, allow GET /items")
        + f"Binaries: {BINARY}\n"
    )
    assert run("--check-drafts", rules_file=server.rules) == "CHECKED"
    assert not server.calls


def test_missing_snapshot_fail_closed(run, server, tmp_path):
    assert run(rules_file=tmp_path / "missing") == "REFUSED_LOCAL"
    assert "--rules-file" in server.output and not server.calls


def test_skill_instructions():
    text = (SKILL / "SKILL.md").read_text()
    assert all(f"`{word}`" in text for word in WORDS)
    assert "--binary" in text and "exec" in text and "ADVISOR.md" in text
    assert "policy.local" in (SKILL / "ADVISOR.md").read_text()


@pytest.mark.parametrize("own", [False, True])
def test_draft_during_wait(run, server, own):
    server.rules.write_text(DRAFT.replace("pending", "rejected"))
    server.later_snapshot = DRAFT.replace("other", "c1") if own else DRAFT
    server.replies.append((200, b"never echo"))
    assert run(*server.retry, rules_file=server.rules) == (
        "APPROVED_LIVE" if own else "REFUSED_DRAFT"
    )
    assert len(server.calls) == (3 if own else 2)


@pytest.mark.parametrize(
    "scope",
    [
        "images.example:443 [L7 rest, allow GET /item*]",
        "*.example:443 [L7 rest, allow GET /items]",
        "images.example:443 [L7 rest, allow GET /items], other.example:443 [L4, any]",
        "images.example:443 [L7 rest, allow GET /items]",
        "images.example:443",
    ],
)
def test_draft_scope_or_missing_filter(run, server, scope):
    server.rules.write_text("Chunk: other\nStatus: pending\nEndpoints: " + scope + "\n")
    assert run(rules_file=server.rules) == "REFUSED_LOCAL"
    assert not server.calls


@pytest.mark.parametrize(
    "field", ["humanApproval", "approval_id", "reviewToken", "reviewID", "approver"]
)
def test_review_field_aliases(run, server, field):
    assert run(intent=f"Get picture {field}=hidden") == "REFUSED_LOCAL"
    assert field in server.output and not server.calls


def test_no_old_hash_without_current_approval(replay):
    out = replay(log="[80] CONFIG:LOADED [hash:abc]\n", denials=[OLD])
    assert "source=UNKNOWN" in out


def test_no_unknown_option_value_in_output(run, server):
    assert run("--hidden", "--hidden") == "REFUSED_LOCAL"
    assert not server.calls


def test_default_worker_must_be_explicit_in_offline_comparison(run, server):
    assert (
        run("--check-drafts", rules_file=server.rules, binary="/missing/worker") == "REFUSED_LOCAL"
    )
    assert "--binary" in server.output and not server.calls


def test_duplicate_valid_worker(run, server):
    assert run("--binary=" + sys.executable) == "REFUSED_LOCAL"
    assert "--binary" in server.output and not server.calls


@pytest.mark.parametrize("field", ["approvedBy", "approvalStatus", "review_id", "reviewToken"])
def test_attestation_in_query(run, server, field):
    assert run(retry_url=URL + "&" + field + "=hidden") == "REFUSED_LOCAL"
    assert field in server.output and not server.calls


@pytest.mark.parametrize(
    "content",
    [
        "Chunk: other\n",
        "Chunk: other\nStatus: pending\n",
        "Chunk: other\nStatus: pending\nEndpoints: ???\n",
    ],
)
def test_unreadable_draft_snapshot(run, server, content):
    server.rules.write_text(content)
    assert run(rules_file=server.rules) == "REFUSED_LOCAL"
    assert "--rules-file" in server.output and not server.calls


def test_reject_two_endpoints(run, server):
    assert run("--endpoints", "images.example,other.example") == "REFUSED_LOCAL"
    assert "--endpoints" in server.output and "one" in server.output and not server.calls


def test_no_policy_origin_override(run, server):
    assert run("--policy-base", "https://other.example") == "REFUSED_LOCAL"
    assert "--policy-base" in server.output and not server.calls
