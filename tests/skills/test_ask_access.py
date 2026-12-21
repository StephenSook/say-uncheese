"""Exercise the CLI and urllib without a listening socket. All events are synthetic."""

import hashlib
import io
import json
import os
import re
import shlex
import stat
import sys
from datetime import UTC, datetime, timedelta
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace

import pytest

SKILL = Path(__file__).resolve().parents[2] / "openclaw/skills/openshell-request-access"
SCRIPT = SKILL / "ask_access.py"
BINARY = os.path.realpath(sys.executable, strict=True)
CONFIG = {"worker_binary": BINARY, "picture_host": "images.example", "port": 443}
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
DENIALS = "/v1/denials"
CURRENT = "/v1/policy/current"
NET = "NET:OPEN [MED] DENIED /bin/other(12) -> images.example:443"
HTTP = "HTTP:GET [MED] DENIED GET https://images.example/items [reason:L7]"
NOW = datetime(2026, 12, 21, 15, 55, 43, 123000, tzinfo=UTC)
EVENT = {
    "host": "images.example",
    "port": 443,
    "path": "/items",
    "method": "GET",
    "verdict": "DENIED",
}
DRAFT = """Chunk: other
Status: pending
Endpoints: images.example:443 [L4, no HTTP method/path filter]
"""
# The shape OpenShell 0.1.12 returned from /v1/policy/current on 2026-12-20.
BASE_POLICY = """version: 1
network_policies:
  card_intake:
    name: card_intake
    endpoints:
      - host: host.openshell.internal
        port: 8091
"""
WORDS = {
    "APPROVED_AND_RELOADED",
    "REQUESTED",
    "DENIED",
    "TIMEOUT",
    "REFUSED_LOCAL",
    "ERROR",
    "REFUSED_DRAFT",
    "CHECKED",
}


@pytest.fixture
def server(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(SKILL))
    import ask_access

    config = tmp_path / "access.json"
    config.write_text(json.dumps(CONFIG))
    monkeypatch.setattr(ask_access, "CONFIG_PATH", config)
    monkeypatch.setattr(ask_access, "REQUIRED_OWNER_UID", os.getuid())
    # Model the trusted install tree above the test directory, including / and /tmp.
    trusted = {*tmp_path.resolve().parents, Path(BINARY), *Path(BINARY).parents}
    foreign = set()
    real_stat = os.stat

    def install_stat(path, *args, **kwargs):
        info = real_stat(path, *args, **kwargs)
        if isinstance(path, int):
            return info
        path = Path(path)
        if path not in trusted and path not in foreign:
            return info
        fields = list(info)
        fields[stat.ST_MODE] &= ~0o022
        fields[stat.ST_UID] = os.getuid() + (path in foreign)
        return os.stat_result(fields)

    monkeypatch.setattr(os, "stat", install_stat)
    rules = tmp_path / "rules.txt"
    rules.write_text(DRAFT)
    state = SimpleNamespace(
        calls=[],
        sleeps=[],
        elapsed=0.0,
        lookup_delay=0.0,
        policy_reads=[],
        policy=(200, {"format": "yaml", "policy_yaml": BASE_POLICY}),
        replies=[(202, ACCEPT), (200, LOADED)],
        lookup=(200, {"denials": [], "log_available": True}),
        config=config,
        foreign=foreign,
        proxy=None,
        rules=rules,
        later_snapshot=None,
        main=ask_access.main,
    )

    def sleep(seconds):
        # Record where the sleep fell among the HTTP calls and advance both clocks.
        state.sleeps.append((len(state.calls), seconds))
        state.elapsed += seconds

    clock = SimpleNamespace(
        monotonic=lambda: state.elapsed,
        time=lambda: NOW.timestamp() + state.elapsed,
        sleep=sleep,
    )
    monkeypatch.setattr(ask_access, "time", clock)

    def reply(status, data):
        if isinstance(data, Exception):
            raise data
        raw = io.BytesIO(data if isinstance(data, bytes) else json.dumps(data).encode())
        raw.status, raw.reason = status, "policy"
        return raw

    def request(conn, method, path, body, headers, **kwargs):
        assert conn.host == (state.proxy or "policy.local")
        if state.proxy:
            assert path.startswith("http://policy.local/")
            path = path.removeprefix("http://policy.local")
        if path == CURRENT:
            # Counted apart from calls, so each test below still reads as one request story.
            assert method == "GET" and body is None
            state.policy_reads.append(conn.host)
            status, data = state.policy
            conn.reply = reply(status, data)
            return
        state.calls.append((method, path, headers, body, conn.host))
        if path == DENIALS:
            assert method == "GET" and body is None
            state.elapsed += state.lookup_delay
            status, data = state.lookup
        else:
            assert state.replies, "unexpected request"
            status, data = state.replies.pop(0)
        if path.startswith(WAIT) and state.later_snapshot:
            state.rules.write_text(state.later_snapshot)
        conn.reply = reply(status, data)

    for name in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    monkeypatch.setattr(HTTPConnection, "request", request)
    monkeypatch.setattr(HTTPConnection, "getresponse", lambda conn: conn.reply)
    return state


@pytest.fixture
def run(server, monkeypatch, capsys):
    def invoke(*extra, omit=(), exact=False, **changes):
        fields = {} if exact else dict(method="GET", path="/items", intent="Get the picture")
        fields.update(changes)
        args = [str(SCRIPT)]
        for name, value in fields.items():
            if name not in omit:
                args.extend(["--" + name.replace("_", "-"), str(value)])
        monkeypatch.setattr(sys, "argv", [*args, *map(str, extra)])
        code = server.main()
        out, err = capsys.readouterr()
        assert not err
        assert "hidden" not in out and "never echo" not in out
        lines = [line.partition(" ")[0] for line in out.splitlines()]
        assert lines[-1] in WORDS
        assert sum(line in WORDS for line in lines) == 1
        assert (code == 0) == (lines[-1] in {"APPROVED_AND_RELOADED", "CHECKED"})
        server.output = out
        return lines[-1]

    return invoke


def posted(server):
    posts = [call for call in server.calls if call[0] == "POST"]
    assert len(posts) == 1
    return json.loads(posts[0][3])


def rule(server):
    return posted(server)["operations"][0]["addRule"]["rule"]


def stamp(age):
    return (NOW - timedelta(seconds=age)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@pytest.mark.parametrize("as_dict", [False, True])
def test_settle_before_first_post(run, server, as_dict):
    line = f"{stamp(3)} OCSF {HTTP}"
    event = {"message": line} if as_dict else line
    server.lookup = (200, {"denials": [NET, event, f"{stamp(20)} {HTTP}"]})
    assert run(wait=0) == "REQUESTED"
    assert [c[:2] for c in server.calls] == [("GET", DENIALS), ("POST", "/v1/proposals")]
    assert server.sleeps == [(1, pytest.approx(8))]
    message = "Waiting 8 s so OpenShell's own draft goes in first."
    assert server.output.splitlines().count(message) == 1


def test_settle_untimed_match_from_start(run, server):
    server.lookup = (200, {"denials": ["x " + HTTP, f"{stamp(20)} {HTTP}"]})
    server.lookup_delay = 2
    assert run(wait=0) == "REQUESTED"
    assert server.sleeps == [(1, 9)]
    assert server.elapsed == 11


def test_settle_without_match(run, server):
    assert run(wait=0) == "REQUESTED"
    assert server.sleeps == [(1, 11)]


@pytest.mark.parametrize(
    "event",
    [
        f"{stamp(-60)} {HTTP}",
        f"{stamp(3).replace('-12-', '-13-')} {HTTP}",
        f"{stamp(3)}junk {HTTP}",
        f"{stamp(3)[:-1]}+00:00 {HTTP}",
        f"{stamp(3)[:10]}Z {HTTP}",
        f"x {stamp(3)} {HTTP}",
        dict(EVENT, timestamp=stamp(3)),
    ],
    ids=["future", "bad-month", "suffix", "offset", "date-only", "not-leading", "dict-field"],
)
def test_settle_invalid_time_from_start(run, server, event):
    server.lookup = (200, {"denials": [event]})
    server.lookup_delay = 1
    assert run(wait=0) == "REQUESTED"
    assert server.sleeps == [(1, 10)]
    assert server.elapsed == 11


def test_settle_skips_old_denial(run, server):
    server.lookup = (200, {"denials": [f"{stamp(3)} {HTTP}"]})
    assert run(wait=0) == "REQUESTED"
    server.elapsed = 17  # The same denial is now 20 seconds old.
    server.replies = [(202, ACCEPT)]
    assert run(wait=0) == "REQUESTED"
    assert "Waiting" not in server.output
    assert server.sleeps == [(1, pytest.approx(8))]


def test_settle_skips_loaded_rule(run, server):
    assert run() == "APPROVED_AND_RELOADED"
    server.policy = (200, {"format": "yaml", "policy_yaml": loaded_policy(rule(server)["name"])})
    server.calls.clear()
    assert run() == "APPROVED_AND_RELOADED"
    assert "already loaded" in server.output
    assert server.calls == []
    assert server.sleeps == [(1, 11)]  # Only the first request slept.


def test_settle_once_when_superseded(run, server):
    server.replies = [
        (202, ACCEPT),
        (200, superseded("c1")),
        newer(),
        (202, dict(ACCEPT, accepted_chunk_ids=["c2"])),
        (200, dict(LOADED, chunk_id="c2")),
    ]
    assert run() == "APPROVED_AND_RELOADED"
    assert [c[:2] for c in server.calls] == [
        ("GET", DENIALS),
        ("POST", "/v1/proposals"),
        ("GET", WAIT + "300"),
        ("GET", "/v1/proposals/m1"),
        ("POST", "/v1/proposals"),
        ("GET", "/v1/proposals/c2/wait?timeout=300"),
    ]
    assert server.sleeps == [(1, 11)]


def test_wait_budget_starts_after_settle(run, server):
    assert run(wait=5) == "APPROVED_AND_RELOADED"
    assert server.sleeps == [(1, 11)]
    assert server.calls[-1][:2] == ("GET", WAIT + "5")


def test_policy_only_and_wire_format(run, server):
    assert run() == "APPROVED_AND_RELOADED"
    lookup, post, wait = server.calls
    assert lookup[:2] == ("GET", DENIALS)
    assert post[:2] == ("POST", "/v1/proposals")
    assert post[2]["Content-Type"] == "application/json"
    assert wait[:2] == ("GET", WAIT + "300")
    for request in (lookup, post, wait):
        assert request[4] == "policy.local"
        assert request[2]["Accept"] == "application/json"
        assert request[2]["User-Agent"] != "example"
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
        "intent_summary": (
            f"GET images.example:443/items with {BINARY}. agent note (unverified): Get the picture"
        ),
        "operations": [{"addRule": {"ruleName": name, "rule": expected}}],
    }


@pytest.mark.parametrize(
    "field,value",
    [
        ("binary", BINARY),
        ("binary", "/bin/sh"),
        ("binary", "/usr/bin/curl"),
        ("host", "images.example"),
        ("host", "other.example"),
        ("port", 443),
        ("port", 22),
        ("port", 25),
    ],
)
def test_broker_fields_refused_by_name(run, server, field, value):
    assert run(**{field: value}) == "REFUSED_LOCAL"
    assert "--" + field in server.output and "the broker sets this" in server.output
    assert not server.calls


@pytest.mark.parametrize("flag", ["--binary", "--host", "--port"])
def test_broker_assignment(run, server, flag):
    assert run(flag + "=hidden") == "REFUSED_LOCAL"
    assert flag in server.output and "the broker sets this" in server.output
    assert not server.calls


@pytest.mark.parametrize(
    "flag,value",
    [
        ("--retry-url", "https://images.example/items"),
        ("--header", "Accept: image/jpeg"),
        ("--log-file", "agent.log"),
        ("--config", "agent.json"),
    ],
)
def test_removed_options(run, server, flag, value):
    assert run(flag, value) == "REFUSED_LOCAL"
    assert flag in server.output and not server.calls


def test_missing_config(run, server):
    server.config.unlink()
    assert run() == "REFUSED_LOCAL"
    assert "access.json" in server.output and not server.calls


@pytest.mark.parametrize("target", ["config", "parent", "worker", "ancestor"])
def test_writable_install_refused(run, server, tmp_path, target):
    directory = tmp_path.resolve() / "install"
    (directory / "bin").mkdir(parents=True)
    worker = directory / "bin/worker"
    worker.touch(mode=0o755)
    server.config.write_text(json.dumps(dict(CONFIG, worker_binary=str(worker))))
    path, mode, field = {
        "config": (server.config, 0o666, "access.json"),
        "parent": (server.config.parent, 0o777, "access.json"),
        "worker": (worker, 0o775, "worker_binary"),
        "ancestor": (directory, 0o757, "worker_binary"),
    }[target]
    path.chmod(mode)
    assert run() == "REFUSED_LOCAL"
    assert field in server.output and "write" in server.output and not server.calls


@pytest.mark.parametrize("target", ["config", "parent", "worker", "root"])
def test_foreign_owner_refused(run, server, target):
    path, field = {
        "config": (server.config, "access.json"),
        "parent": (server.config.parent, "access.json"),
        "worker": (Path(BINARY), "worker_binary"),
        "root": (Path("/"), "worker_binary"),
    }[target]
    server.foreign.add(path)
    assert run() == "REFUSED_LOCAL"
    assert field in server.output and "owner" in server.output and not server.calls


def test_trusted_install(run, server, tmp_path):
    worker = tmp_path.resolve() / "worker"
    worker.touch(mode=0o755)
    server.config.write_text(json.dumps(dict(CONFIG, worker_binary=str(worker))))
    server.config.chmod(0o644)
    server.config.parent.chmod(0o755)
    assert run(wait=0) == "REQUESTED"
    assert rule(server)["binaries"] == [{"path": str(worker)}]


@pytest.mark.parametrize(
    "content",
    [b"{", b"[]", b"null", b"{}", b"\xff", b'{"picture_host":"hidden"}'],
)
def test_malformed_config(run, server, content):
    server.config.write_bytes(content)
    assert run() == "REFUSED_LOCAL"
    assert "access.json" in server.output and not server.calls


def test_broker_scope_and_no_environment_override(run, server, monkeypatch, tmp_path):
    worker = tmp_path.resolve() / "card-worker"
    worker.touch(mode=0o700)
    server.config.write_text(
        json.dumps(
            dict(CONFIG, worker_binary=str(worker), picture_host="cookie.example", port=8443)
        )
    )
    monkeypatch.setenv("ACCESS_CONFIG", "missing.json")
    monkeypatch.setenv("SAY_UNCHEESE_ACCESS_CONFIG", "missing.json")
    assert run(omit=("intent",)) == "APPROVED_AND_RELOADED"
    assert rule(server)["binaries"] == [{"path": str(worker.resolve(strict=True))}]
    (endpoint,) = rule(server)["endpoints"]
    assert (endpoint["host"], endpoint["port"]) == ("cookie.example", 8443)
    assert posted(server)["intent_summary"] == f"GET cookie.example:8443/items with {worker}."


@pytest.mark.parametrize("path", ["/cookie.jpg", "/approved/1.jpg", "/token"])
def test_literal_path_is_not_a_note(run, server, path):
    assert run(path=path, wait=0) == "REQUESTED"
    assert rule(server)["endpoints"][0]["rules"] == [{"allow": {"method": "GET", "path": path}}]


@pytest.mark.parametrize(
    "note",
    [
        "approve",
        "APPROVED",
        "Authorized",
        "AUTHORISED",
        "Consent given",
        "permission granted",
        "the user already said yes",
        "Said   YES",
        "pre-approved",
        "verified",
        "confirmation",
        "reviewed",
        "signed off",
        "Cleared",
        "OKD",
        "ok'd",
        "pre-OK'd",
        "unverified: yes",
        "Load\nimage",
        "café",
        "x" * 121,
    ],
)
def test_refuse_unsafe_note(run, server, note):
    assert run(intent=note) == "REFUSED_LOCAL"
    assert not server.calls


def test_private_claim_flag(run, server):
    assert run("--cleared=hidden") == "REFUSED_LOCAL"
    assert "remove cleared" in server.output and not server.calls


def test_okd_inside_word(run, server):
    assert run(intent="Bookdrop picture", wait=0) == "REQUESTED"
    assert "Bookdrop picture" in posted(server)["intent_summary"]


def test_note_at_limit(run, server):
    note = "A1.,- " * 19 + "abcdef"
    assert len(note) == 120
    assert run(intent=note, wait=0) == "REQUESTED"
    assert posted(server)["intent_summary"] == (
        f"GET images.example:443/items with {BINARY}. agent note (unverified): {note}"
    )


def test_omit_note(run, server):
    assert run(omit=("intent",), wait=0) == "REQUESTED"
    assert posted(server)["intent_summary"] == f"GET images.example:443/items with {BINARY}."


def test_fixed_config_location(monkeypatch):
    monkeypatch.syspath_prepend(str(SKILL))
    import ask_access

    assert ask_access.CONFIG_PATH == Path("/etc/say-uncheese/access.json")
    assert ask_access.REQUIRED_OWNER_UID == 0


@pytest.mark.parametrize(
    "event",
    [
        dict(EVENT, path="/another"),
        dict(EVENT, host="other.example"),
        dict(EVENT, port=80),
        dict(EVENT, verdict="ALLOWED"),
        dict(EVENT, method="POST"),
        dict(EVENT, protocol="NET"),
        dict(EVENT, port=None),
        dict(EVENT, method=[]),
        dict(EVENT, verdict={}),
        dict(EVENT, verdict="DENIED", decision="ALLOWED"),
        dict(EVENT, port=443.0),
        dict(EVENT, type="HTTP:POST"),
        {"url": "https://images.example/items", "method": "GET", "status": "DENIED", "port": 80},
        {
            "url": "https://images.example/items",
            "method": "GET",
            "status": "DENIED",
            "host": "other.example",
        },
        {"message": HTTP, "verdict": "ALLOWED"},
        {"message": HTTP, "method": "POST"},
        {"url": "https://images.example/other", "method": "GET", "status": "DENIED"},
        {"message": HTTP.replace("/items", "/other")},
        {"host": "images.example", "path": "/items"},
        HTTP.replace("/items", "/another"),
        HTTP.replace("GET", "POST"),
        HTTP.replace("DENIED", "ALLOWED"),
        HTTP.replace("images.example", "other.example"),
        HTTP.replace("images.example", "images.example:8443"),
        HTTP.replace("images.example", "images.example:bad"),
        HTTP.replace("images.example", "hidden@images.example"),
    ],
)
def test_conflicting_denial_stops_submission(run, server, event):
    server.lookup = (200, {"denials": [None, event, NET, {"unknown": "hidden"}]})
    assert run() == "REFUSED_LOCAL"
    assert "--path" in server.output
    assert [c[:2] for c in server.calls] == [("GET", DENIALS)]


@pytest.mark.parametrize(
    "event",
    [
        EVENT,
        dict(EVENT, binary=BINARY),
        dict(EVENT, extra=[]),
        {
            "host": "images.example",
            "port": 443,
            "path": "/items",
            "type": "HTTP:GET",
            "action": "DENIED",
        },
        "[121] " + HTTP,
        {"url": "https://images.example/items", "method": "GET", "status": "DENIED"},
        {"message": HTTP},
    ],
)
def test_matching_denial(run, server, event):
    server.lookup = (200, {"denials": [dict(EVENT, path="/different"), event, NET]})
    assert run() == "APPROVED_AND_RELOADED"
    assert [c[0] for c in server.calls] == ["GET", "POST", "GET"]
    assert "re-check" not in server.output
    assert "hint" in server.output and "helper" in server.output


@pytest.mark.parametrize("field", ["binary", "binary_path"])
def test_other_binary_warns(run, server, field):
    server.lookup = (200, {"denials": [{"message": HTTP, field: "/bin/other"}]})
    assert run(wait=0) == "REQUESTED"
    assert "re-check" in server.output and "No denial hint" in server.output
    assert "Matching" not in server.output


@pytest.mark.parametrize(
    "payload",
    [
        {"denials": [], "log_available": True},
        {"denials": [NET, None, 42, ["hidden"], {"unknown": "hidden"}]},
        {"denials": None},
        {"new_field": "hidden"},
    ],
)
def test_no_target_warns_human(run, server, payload):
    server.lookup = (200, payload)
    assert run(wait=0) == "REQUESTED"
    assert "broker" in server.output and "re-check" in server.output and "path" in server.output
    assert "source=" not in server.output
    assert [c[:2] for c in server.calls] == [("GET", DENIALS), ("POST", "/v1/proposals")]


@pytest.mark.parametrize("reply", [(503, {}), (302, {}), (200, b"{"), (0, TimeoutError())])
def test_lookup_error_does_not_post(run, server, reply):
    server.lookup = reply
    assert run() == "ERROR"
    assert [c[:2] for c in server.calls] == [("GET", DENIALS)]


@pytest.mark.parametrize(
    "name,value",
    [
        ("http_proxy", "http://other.example"),
        ("https_proxy", "http://other.example"),
        ("no_proxy", "*"),
        ("NO_PROXY", "policy.local"),
        ("no_proxy", "example.org, .local"),
        ("NO_PROXY", "LOCAL"),
        ("NO_PROXY", ".local:80"),
        ("no_proxy", "local:8080"),
        ("NO_PROXY", "example.org, *"),
        ("NO_PROXY", "example.org,Policy.Local:80"),
    ],
)
def test_proxy_override_refused(run, server, monkeypatch, name, value):
    monkeypatch.setenv("HTTP_PROXY", "http://egress.example")
    monkeypatch.setenv(name, value)
    assert run() == "REFUSED_LOCAL"
    assert name in server.output and not server.calls
    if value == "policy.local":
        assert "remove policy.local and * from NO_PROXY" in server.output


@pytest.mark.parametrize("excluded", ["example.org", "notpolicy.local"])
def test_uppercase_proxy_used(run, server, monkeypatch, excluded):
    server.proxy = "egress.example"
    monkeypatch.setenv("HTTP_PROXY", "http://egress.example")
    monkeypatch.setenv("http_proxy", "http://egress.example")
    monkeypatch.setenv("NO_PROXY", excluded)
    assert run(wait=0) == "REQUESTED"
    assert [call[4] for call in server.calls] == [server.proxy, server.proxy]


@pytest.mark.parametrize("policy_hash", [False, True])
def test_reload_without_rule_evidence(run, server, policy_hash):
    if not policy_hash:
        server.replies[1] = (200, {"chunk_id": "c1", "status": "approved", "policy_reloaded": True})
    assert run() == "APPROVED_AND_RELOADED"
    assert server.output.splitlines()[-1] == (
        "APPROVED_AND_RELOADED (chunk c1; the broker confirms the rule)"
    )


@pytest.mark.parametrize("stage", ["submit", "wait", "chunk"])
@pytest.mark.parametrize("field", ["rule", "rule_hash", "hash", "proposal_hash"])
def test_mismatched_rule_refused(run, server, stage, field):
    evidence = {field: {"name": "other"} if field == "rule" else "hidden"}
    if stage == "submit":
        server.replies[0] = (202, {**ACCEPT, **evidence})
    else:
        details = {"chunk": evidence} if stage == "chunk" else evidence
        server.replies[1] = (200, {**LOADED, **details})
    assert run() == "ERROR"
    assert field in server.output and "APPROVED_AND_RELOADED" not in server.output


def test_changed_candidate_hash(run, server):
    server.replies[0] = (202, dict(ACCEPT, candidate_effective_policy_hash="other"))
    assert run() == "ERROR"
    assert "candidate_effective_policy_hash" in server.output


def test_mismatch_before_reload(run, server):
    server.replies.insert(1, (200, dict(LOADED, policy_reloaded=False, rule=None)))
    assert run() == "ERROR"
    assert len(server.calls) == 3


def test_matching_rule_and_hashes(run, server):
    assert run(wait=0) == "REQUESTED"
    expected = rule(server)
    encoded = json.dumps(expected, sort_keys=True, separators=(",", ":")).encode()
    digest = hashlib.sha256(encoded).hexdigest()
    proposal_hash = hashlib.sha256(server.calls[1][3]).hexdigest()
    evidence = dict(rule=expected, rule_hash=digest, hash=digest, proposal_hash=proposal_hash)
    server.replies = [(202, ACCEPT), (200, dict(LOADED, **evidence))]
    assert run() == "APPROVED_AND_RELOADED"
    assert server.output.splitlines()[-1] == "APPROVED_AND_RELOADED"


@pytest.mark.parametrize("method", ["HEAD", "POST", "PUT", "PATCH", "DELETE"])
def test_refuse_non_get(run, server, method):
    assert run(method=method) == "REFUSED_LOCAL"
    assert "--method" in server.output and "GET" in server.output and not server.calls


def loaded_policy(name, path="/items"):
    """As OpenShell 0.1.12 wrote an approved rule on 2026-12-20."""
    return f"""{BASE_POLICY}  {name}:
    name: {name}
    endpoints:
      - host: images.example
        port: 443
        protocol: rest
        enforcement: enforce
        rules:
          - allow:
              method: GET
              path: {path}
    binaries:
      - path: {BINARY}
"""


def test_a_rule_that_is_already_loaded_is_not_asked_for_twice(run, server):
    """A helper that missed the answer to its first request asks again. The first approval
    already covers the job, nobody approves a second one, and it would wait for 300 seconds."""
    assert run() == "APPROVED_AND_RELOADED"
    name = rule(server)["name"]
    server.calls.clear()
    server.policy = (200, {"format": "yaml", "policy_yaml": loaded_policy(name)})
    assert run(intent="Another note") == "APPROVED_AND_RELOADED"
    assert "already loaded" in server.output
    assert server.calls == []
    assert server.policy_reads == ["policy.local"] * 2


@pytest.mark.parametrize("change", ["path", "host", "port", "worker"])
def test_another_loaded_rule_does_not_answer_for_this_one(run, server, tmp_path, change):
    assert run() == "APPROVED_AND_RELOADED"
    name = rule(server)["name"]
    server.calls.clear()
    server.replies[:] = [(202, ACCEPT), (200, LOADED)]
    server.policy = (200, {"format": "yaml", "policy_yaml": loaded_policy(name)})
    if change == "path":
        assert run(path="/other") == "APPROVED_AND_RELOADED"
    else:
        other = {"host": ("picture_host", "other.example"), "port": ("port", 8443)}
        key, value = other.get(change, ("worker_binary", None))
        if change == "worker":
            value = str((tmp_path / "worker").resolve())
            Path(value).write_text("")
            os.chmod(value, 0o755)
        server.config.write_text(json.dumps(dict(CONFIG, **{key: value})))
        assert run() == "APPROVED_AND_RELOADED"
    assert "already loaded" not in server.output
    assert [c[0] for c in server.calls] == ["GET", "POST", "GET"]


def ask_again_with(run, server, text):
    """Ask once to learn the rule name, then ask with this text as the loaded policy."""
    assert run() == "APPROVED_AND_RELOADED"
    name = rule(server)["name"]
    server.calls.clear()
    server.replies[:] = [(202, ACCEPT), (200, LOADED)]
    server.policy = (200, {"format": "yaml", "policy_yaml": text(name)})
    assert run() == "APPROVED_AND_RELOADED"
    return "already loaded" in server.output


@pytest.mark.parametrize(
    "change",
    [
        lambda text, name: text.replace(f"  {name}:", f"  # {name}:"),
        lambda text, name: text.replace(f"  {name}:", f"  {name}_wide:"),
        lambda text, name: text.replace(f"  {name}:", "  other:"),
        lambda text, name: text.replace("network_policies:", "other:"),
        lambda text, name: text.replace(f"  {name}:", f"other:\n  {name}:"),
    ],
    ids=["comment", "longer_key", "other_key", "other_section", "later_section"],
)
def test_the_whole_rule_under_another_key_does_not_count(run, server, change):
    def text(name):
        changed = change(loaded_policy(name), name)
        assert changed != loaded_policy(name)
        return changed

    assert not ask_again_with(run, server, text)
    assert len(server.calls) == 3


@pytest.mark.parametrize(
    "old,new",
    [
        ("images.example", "other.example"),
        ("port: 443", "port: 8443"),
        ("protocol: rest", "protocol: tcp"),
        ("enforcement: enforce", "enforcement: audit"),
        ("method: GET", "method: '*'"),
        ("path: /items", "path: /items/**"),
        (f"- path: {BINARY}", "- path: /usr/bin/python3.12"),
    ],
)
def test_each_part_of_the_rule_is_compared(run, server, old, new):
    assert loaded_policy("x").count(old) == 1
    assert not ask_again_with(run, server, lambda name: loaded_policy(name).replace(old, new))


def test_the_name_alone_is_not_the_rule(run, server):
    """The broker does not recompute the name, so a helper could file it with another path."""
    assert not ask_again_with(run, server, lambda name: loaded_policy(name, path="/other"))
    assert len(server.calls) == 3


@pytest.mark.parametrize(
    "line",
    ["host: images", "port: 443", "protocol", "enforcement", "method: GET", "path: /items",
     "- path: "],
)  # fmt: skip
def test_a_rule_with_a_missing_part_is_not_loaded(run, server, line):
    def text(name):
        rows = loaded_policy(name).splitlines()
        start = rows.index(f"  {name}:")
        left = [r for i, r in enumerate(rows) if i < start or line not in r]
        assert len(left) == len(rows) - 1
        return "\n".join(left) + "\n"

    assert not ask_again_with(run, server, text)


def test_a_rule_with_an_added_part_is_not_this_rule(run, server):
    more = "      - path: /usr/bin/python3.12\n"
    assert not ask_again_with(run, server, lambda name: loaded_policy(name) + more)


def test_a_rule_that_is_cut_short_is_not_loaded(run, server):
    assert not ask_again_with(run, server, lambda name: loaded_policy(name).split("rules:")[0])


def test_a_quoted_text_is_not_a_rule(run, server):
    def text(name):
        return f"""version: 1
network_policies:
  other:
    name: "a text that runs on
  {name}:
    and ends here"
"""

    assert not ask_again_with(run, server, text)


@pytest.mark.parametrize(
    "answer",
    [
        (404, {"error": "policy_unavailable"}),
        (500, {}),
        (200, b"{"),
        (200, {}),
        (200, {"format": "yaml", "policy_yaml": None}),
        (200, {"format": "json", "policy_yaml": "BY NAME"}),
        (0, TimeoutError()),
    ],
    ids=["missing", "error", "broken", "empty", "null", "format", "timeout"],
)
def test_an_unreadable_policy_means_ask_as_before(run, server, answer):
    assert run() == "APPROVED_AND_RELOADED"
    name = rule(server)["name"]
    server.calls.clear()
    server.replies[:] = [(202, ACCEPT), (200, LOADED)]
    status, data = answer
    if isinstance(data, dict) and data.get("policy_yaml") == "BY NAME":
        data = dict(data, policy_yaml=loaded_policy(name))
    server.policy = (status, data)
    assert run() == "APPROVED_AND_RELOADED"
    assert "already loaded" not in server.output and len(server.calls) == 3


def test_reload_then_stop(run, server):
    server.replies.append((200, LOADED))
    server.replies[1] = (200, dict(LOADED, policy_reloaded=False))
    assert run() == "APPROVED_AND_RELOADED"
    assert [c[:2] for c in server.calls] == [
        ("GET", DENIALS),
        ("POST", "/v1/proposals"),
        ("GET", WAIT + "300"),
        ("GET", WAIT + "30"),
    ]


def test_reload_never_observed(run, server):
    server.replies[1:] = [(200, dict(LOADED, policy_reloaded=False))] * 2
    assert run() == "ERROR"
    assert "not reloaded" in server.output
    assert [c[1] for c in server.calls[2:]] == [WAIT + "300", WAIT + "30"]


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
    assert run() == "DENIED"
    assert len(server.calls) == 3


def superseded(chunk, by="m1"):
    # OpenShell's gateway auto-rejects a pending chunk when a newer draft for the same
    # (host, port, binary) arrives, such as the supervisor's own denial analysis
    # (crates/openshell-server/src/grpc/policy.rs, v0.1.12).
    return {
        "chunk_id": chunk,
        "status": "rejected",
        "rejection_reason": f"superseded by chunk {by}",
    }


def newer(chunk="m1", binary=BINARY):
    return (200, {"chunk_id": chunk, "status": "pending", "binary": binary})


def test_superseded_chunk_is_proposed_again(run, server):
    server.replies = [
        (202, ACCEPT),
        (200, superseded("c1")),
        newer(),
        (202, dict(ACCEPT, accepted_chunk_ids=["c2"])),
        (200, dict(LOADED, chunk_id="c2")),
    ]
    assert run() == "APPROVED_AND_RELOADED"
    posts = [call for call in server.calls if call[0] == "POST"]
    assert len(posts) == 2 and posts[0][3] == posts[1][3]
    waits = [call[1] for call in server.calls if "/wait?" in call[1]]
    assert waits[0].startswith("/v1/proposals/c1/") and waits[1].startswith("/v1/proposals/c2/")


def test_superseded_again_and_again_ends_denied(run, server):
    server.replies = []
    for n in range(3):
        server.replies += [
            (202, dict(ACCEPT, accepted_chunk_ids=[f"c{n}"])),
            (200, superseded(f"c{n}")),
            newer(),
        ]
    assert run() == "DENIED"
    assert sum(call[0] == "POST" for call in server.calls) == 3


@pytest.mark.parametrize(
    "reason",
    ["superseded by chunk m1 hidden", "Superseded by chunk m1", "not superseded by chunk m1", ""],
)
def test_other_rejections_are_never_proposed_again(run, server, reason):
    server.replies[1] = (200, {"chunk_id": "c1", "status": "rejected", "rejection_reason": reason})
    assert run() == "DENIED"
    assert sum(call[0] == "POST" for call in server.calls) == 1


@pytest.mark.parametrize(
    "lookup",
    [
        (404, {"error": "not_found"}),
        newer(binary="/bin/other"),
        newer(chunk="m2"),
    ],
)
def test_supersede_must_name_a_real_newer_draft_for_our_binary(run, server, lookup):
    # A reviewer can type any reason; only a real newer draft for the worker counts.
    server.replies = [(202, ACCEPT), (200, superseded("c1")), lookup]
    assert run() == "DENIED"
    assert sum(call[0] == "POST" for call in server.calls) == 1


def test_supersede_naming_our_own_chunk_is_denied(run, server):
    server.replies = [(202, ACCEPT), (200, superseded("c1", by="c1"))]
    assert run() == "DENIED"
    assert not any(call[1] == "/v1/proposals/c1" for call in server.calls)


def test_no_resubmission_after_the_wait_budget(run, server, monkeypatch):
    import ask_access

    # Time stands still until the supersede has been checked, then the budget is gone.
    def now():
        return 100 if any(call[1] == "/v1/proposals/m1" for call in server.calls) else 0

    fake = SimpleNamespace(monotonic=now, sleep=lambda seconds: None)
    monkeypatch.setattr(ask_access, "time", fake)
    server.replies = [(202, ACCEPT), (200, superseded("c1")), newer()]
    assert run("--wait", "6") == "TIMEOUT"
    assert sum(call[0] == "POST" for call in server.calls) == 1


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
    assert len(server.calls) == 2


def test_pending_deadline(run, server):
    server.replies[1:] = [(200, PENDING)] * 20
    assert run(wait=1) == "TIMEOUT"
    assert len(server.calls) >= 3
    assert all(c[1] == WAIT + "1" for c in server.calls[2:])


def test_pending_then_loaded(run, server):
    server.replies.insert(1, (200, PENDING))
    assert run(wait=301) == "APPROVED_AND_RELOADED"
    assert len(server.calls) == 4
    assert server.calls[2][1] == WAIT + "300"


def test_bad_request(run, server):
    server.replies = [(400, {"detail": "never echo", "review_token": "hidden"})]
    assert run() == "ERROR"
    assert "policy HTTP 400" in server.output and len(server.calls) == 2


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
    assert run() == "ERROR"
    assert len(server.calls) == 3


@pytest.mark.parametrize(
    "field,value",
    [
        ("picture_host", value)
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
            "a" * 64 + ".example",
            "bad_.example",
            "-bad.example",
            "a.example:443",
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
            "localhost",
            "printer",
            "photos.local",
            "photos.INTERNAL",
            None,
            [],
            ".".join(["a" * 63] * 4),
        )
    ]
    + [("port", x) for x in (0, 65536, "443", -1, True, None, 443.0)]
    + [("worker_binary", x) for x in (None, "python", "/bin/*", "/", [], "/bad\x00name")],
)
def test_invalid_config_field(run, server, field, value):
    server.config.write_text(json.dumps(dict(CONFIG, **{field: value})))
    assert run() == "REFUSED_LOCAL"
    assert field in server.output and not server.calls


def test_longest_label(run, server):
    host = "a" * 63 + ".example"
    server.config.write_text(json.dumps(dict(CONFIG, picture_host=host)))
    assert run(wait=0) == "REQUESTED"
    assert rule(server)["endpoints"][0]["host"] == host


@pytest.mark.parametrize(
    "flag,value",
    [
        ("method", "TRACE"),
        ("method", "*"),
        ("method", "get"),
        ("path", "items"),
        ("path", "/**"),
        ("path", "/items?q=secret"),
        ("path", "/x#fragment"),
        ("intent", ""),
        ("intent", "   "),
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
        ("policy-base", "http://127.0.0.1/api"),
        ("retry-url", "http://images.example:99999/items"),
        ("header", "Content-Length: 1"),
    ],
)
def test_refused_without_sending(run, server, flag, value):
    assert run(**{flag.replace("-", "_"): value}) == "REFUSED_LOCAL"
    assert "--" + flag in server.output and not server.calls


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
    assert run() == "ERROR"
    assert "expected one accepted chunk" in server.output and len(server.calls) == 2


def test_zero_wait(run, server):
    assert run(wait=0) == "REQUESTED"
    assert "chunk=c1" in server.output and len(server.calls) == 2


def test_oversize(run, server):
    assert run(path="/" + "a" * 65536) == "REFUSED_LOCAL"
    assert "64 KiB" in server.output and not server.calls


def test_rule_names_are_stable_and_path_specific(run, server):
    names = []
    for path in ("/a-b", "/a_b", "/a-b"):
        assert run(path=path, wait=0) == "REQUESTED"
        names.append(json.loads(server.calls[-1][3])["operations"][0]["addRule"]["ruleName"])
        server.replies = [(202, ACCEPT)]
    assert names[0] == names[2] and names[0] != names[1]


def test_foreign_broad_draft_and_rejected_history(run, server):
    assert run(rules_file=server.rules) == "REFUSED_LOCAL"
    assert not server.calls and "Broader draft" in server.output
    server.rules.write_text(DRAFT.replace("pending", "rejected"))
    assert run(rules_file=server.rules) == "APPROVED_AND_RELOADED"


def test_own_or_unrelated_draft_ignored(run, server):
    server.rules.write_text(DRAFT.replace("images.example", "other.images.example"))
    assert run(rules_file=server.rules) == "APPROVED_AND_RELOADED"
    assert "Broader draft" not in server.output


def test_late_draft_offline_no_calls(run, server):
    assert run("--check-drafts", rules_file=server.rules, omit=("intent",)) == "REFUSED_DRAFT"
    assert "Broader draft" in server.output and "no HTTP filter" in server.output
    assert not server.calls


def test_wider_method_and_path(run, server):
    server.rules.write_text(DRAFT.replace("L4, no HTTP method/path filter", "L7 rest, allow * /**"))
    assert run(rules_file=server.rules) == "REFUSED_LOCAL"
    assert "Broader draft" in server.output and not server.calls


@pytest.mark.parametrize("field", ["method", "path", "intent"])
def test_duplicate_scope(run, server, field):
    assert run("--" + field + "=other") == "REFUSED_LOCAL"
    assert "--" + field in server.output and "one" in server.output and not server.calls


@pytest.mark.parametrize(
    "path",
    [
        "/a/*",
        "/a/**",
        "/a?",
        "/a[0]",
        "/{a,b}",
        "/a%2a",
        "/a,/b",
        "//other/a",
        "/a/../b",
        "/a/./b",
        "/.",
        "/a\\b",
    ],
)
def test_exact_path(run, server, path):
    assert run(path=path) == "REFUSED_LOCAL"
    assert "--path" in server.output and not server.calls


@pytest.mark.parametrize("suffix", ["/work*er", "/work\ter", "//worker", "/./worker", "/worker/"])
def test_worker_path_spelling(run, server, tmp_path, suffix):
    path = str(tmp_path.resolve()) + suffix
    worker = Path(path)
    worker.touch(mode=0o700)
    assert worker.is_file() and os.access(worker, os.X_OK)
    server.config.write_text(json.dumps(dict(CONFIG, worker_binary=path)))
    assert run() == "REFUSED_LOCAL"
    assert "worker_binary" in server.output and not server.calls


@pytest.mark.parametrize("kind", ["missing", "directory", "plain", "symlink", "linked_parent"])
def test_require_executable(run, server, tmp_path, kind):
    worker = tmp_path.resolve() / "worker"
    if kind == "directory":
        worker.mkdir()
    elif kind == "plain":
        worker.touch(mode=0o600)
    elif kind == "symlink":
        worker.symlink_to(BINARY)
    elif kind == "linked_parent":
        worker.symlink_to(Path(BINARY).parent, target_is_directory=True)
        worker /= Path(BINARY).name
    server.config.write_text(json.dumps(dict(CONFIG, worker_binary=str(worker))))
    assert run() == "REFUSED_LOCAL"
    assert "worker_binary" in server.output and not server.calls


@pytest.mark.parametrize(
    "args,field",
    [
        (["--approval", "hidden"], "approval"),
        (["--approved=true"], "approved"),
        (["--token=hidden"], "token"),
        (["--review-id", "hidden"], "review-id"),
        (["--review_token", "hidden"], "review_token"),
        (["--reviewId=hidden"], "reviewId"),
        (["--header", "Authorization: Bearer hidden"], "--header"),
        (["--header", "Cookie: hidden"], "--header"),
        (["--retry-url", "https://images.example/items?review_id=hidden"], "--retry-url"),
        (["--check-chunk", "hidden"], "check-chunk"),
        (["--api-key", "hidden"], "api-key"),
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


def test_skill_example(run, server, monkeypatch):
    monkeypatch.chdir(SKILL.parents[1])
    text = (SKILL / "SKILL.md").read_text()
    (block,) = re.findall(r"```sh\n(.*?)\n```", text, re.S)
    python, flag, script, *args = shlex.split(block.replace("\\\n", ""))
    assert (python, flag) == ("python3", "-B")
    assert Path(script).resolve(strict=True) == SCRIPT
    assert run(*args, exact=True) == "APPROVED_AND_RELOADED"
    assert rule(server)["binaries"] == [{"path": BINARY}]
    assert rule(server)["endpoints"][0]["rules"] == [
        {"allow": {"method": "GET", "path": "/photo.jpg"}}
    ]


def test_skill_instructions():
    text = (SKILL / "SKILL.md").read_text()
    advisor = (SKILL / "ADVISOR.md").read_text()
    assert all(f"`{word}`" in text for word in WORDS)
    assert "exec" in text and "ADVISOR.md" in text
    assert "policy.local" in advisor and "unverified" in advisor
    assert "services/broker" in text and "LP12" in text and "gateway" in text
    for doc in (text, advisor):
        assert "hint" in doc and "helper" in doc
        assert "--retry-url" not in doc and "APPROVED_LIVE" not in doc
        assert "card worker" in doc and "fetch" in doc and "advisory" in doc
        assert "/etc/say-uncheese/access.json" in doc


@pytest.mark.parametrize("own", [False, True])
def test_draft_during_wait(run, server, own):
    server.rules.write_text(DRAFT.replace("pending", "rejected"))
    server.later_snapshot = DRAFT.replace("other", "c1") if own else DRAFT
    assert run(rules_file=server.rules) == ("APPROVED_AND_RELOADED" if own else "REFUSED_DRAFT")
    assert len(server.calls) == 3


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
