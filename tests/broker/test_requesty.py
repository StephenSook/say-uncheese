"""Exercise the hosted helper with local files and process doubles."""

import json
import socket
import subprocess
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest

from services.broker import openclaw_profile as op
from services.broker.gateway import Gateway
from services.ledger import Ledger
from tests.broker.test_helpers import PICTURE_SHA, FakeIntake, job, reply, runner
from tests.broker.test_openclaw_profile import make_profile, transcript_db

MODEL = "nvidia/nemotron-3.5-lightning-30b-a3b"


def test_requesty_provider():
    route = op.requesty_route(MODEL)
    assert route.model_id == f"requesty/{MODEL}"
    assert route.auth_env == "REQUESTY_API_KEY"
    assert route.provider == {
        "baseUrl": "https://router.requesty.ai/v1",
        "api": "openai-completions",
        "apiKey": "host-model-proxy",
        "timeoutSeconds": 300,
        "models": [{"id": MODEL, "name": MODEL}],
    }
    url = "https://router.example.test/v1"
    assert op.requesty_route(MODEL, url).provider["baseUrl"] == url


def test_requesty_profile_passes_isolation_check(tmp_path, monkeypatch):
    monkeypatch.setenv("REQUESTY_API_KEY", uuid4().hex)
    profile = make_profile(tmp_path)
    profile.model = op.requesty_route(MODEL)
    cfg = json.loads((profile.build() / "openclaw.json").read_text())
    op.check(cfg)
    assert cfg["agents"]["defaults"]["model"]["primary"] == f"requesty/{MODEL}"
    assert cfg["models"]["providers"] == {
        "requesty": profile.model.provider
        | {"baseUrl": f"http://127.0.0.1:{op.DEFAULT_PROXY_PORT}"}
    }


def test_no_profile_gets_requesty_key(tmp_path, monkeypatch):
    gateway = Gateway(prefix=tmp_path)
    gateway.state = tmp_path
    profile = op.HelperProfile(gateway, op.ollama_route(), "image", tmp_path / "policy")
    baseline = gateway.env()
    marker = uuid4().hex
    monkeypatch.setenv("REQUESTY_API_KEY", marker)
    monkeypatch.setenv("OTHER_PRIVATE_SETTING", uuid4().hex)
    assert not profile.model.auth_env
    if "REQUESTY_API_KEY" in gateway.env() or profile.env() != baseline:
        pytest.fail("Gateway or Ollama inherited a private setting")
    profile.model = op.requesty_route(MODEL)
    if profile.env() != baseline:
        pytest.fail("Hosted helper inherited a private setting")
    if gateway.env() != baseline:
        pytest.fail("Hosted profile changed the gateway environment")


@pytest.mark.parametrize("value", [None, "", " \t\n"])
def test_requesty_requires_key(tmp_path, monkeypatch, capsys, value):
    profile = make_profile(tmp_path)
    profile.model = op.requesty_route(MODEL)
    monkeypatch.setenv("OTHER_PRIVATE_SETTING", uuid4().hex)
    monkeypatch.delenv("REQUESTY_API_KEY", raising=False)
    if value is not None:
        monkeypatch.setenv("REQUESTY_API_KEY", value)
    with pytest.raises(op.ProfileError, match="^Missing REQUESTY_API_KEY$"):
        profile.env()
    if any(capsys.readouterr()):
        pytest.fail("Missing key check printed output")


def test_wrapper_removes_requesty_key_before_exec(tmp_path, monkeypatch):
    monkeypatch.setenv("REQUESTY_API_KEY", uuid4().hex)
    profile = make_profile(tmp_path)
    profile.model = op.requesty_route(MODEL)
    profile.gateway.cli = Path("/bin/sh")
    wrapper = profile.build() / "openshell-wrap.sh"
    subprocess.run([wrapper, "-c", 'test -z "${REQUESTY_API_KEY+x}"'], check=True)


def test_requesty_key_stays_out_of_profile_and_attempt(tmp_path, monkeypatch):
    marker = uuid4().hex
    monkeypatch.setenv("REQUESTY_API_KEY", marker)
    profile = make_profile(tmp_path)
    profile.model = op.requesty_route(MODEL)
    transcript_db(profile, [("s1", 1, "t1", "tool", "{}", None)])
    intake = FakeIntake(tmp_path)

    def run(args, *, env, **kwargs):
        if "REQUESTY_API_KEY" in env or marker in env.values():
            pytest.fail("Hosted process received the key")
        if args[3] == "sandbox":
            box = dict(backendId="openshell", sessionKey=job().session_key, containerName="sb-1")
            return subprocess.CompletedProcess(args, 0, json.dumps({"containers": [box]}), "")
        intake.store()
        output = reply(marker, session_id="s1")
        output.stderr = marker
        return output

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(op, "_run_turn", run)
    monkeypatch.setattr(op, "_load_value", lambda *args: json.dumps({"text": marker}).encode())
    with closing(Ledger(tmp_path / "ledger.sqlite")) as ledger:
        ledger.grant(PICTURE_SHA)
        result = runner(tmp_path, ledger, profile, intake).make_card(job())
    attempt = Path(result.attempt)
    files = ("job.json", "summary.json", "turn-warm.json", "turn-card.json", "transcript.jsonl")
    for name in files:
        assert (attempt / name).stat().st_size > 0
    for root in (profile.dir, attempt):
        for path in root.rglob("*"):
            if path.is_file() and marker.encode() in path.read_bytes():
                pytest.fail(f"Private value in {path.name}")
    assert "host-model-proxy" in (attempt / "transcript.jsonl").read_text()
    turn = json.loads((attempt / "turn-card.json").read_text())
    assert turn["reply"] == turn["stderr"] == "host-model-proxy"


def test_hosted_turn_refuses_a_key_written_to_the_profile(tmp_path, monkeypatch):
    marker = uuid4().hex
    monkeypatch.setenv("REQUESTY_API_KEY", marker)
    profile = make_profile(tmp_path)
    profile.model = op.requesty_route(MODEL)
    profile.build()
    leak = profile.dir / "agents" / "main" / "models.json"

    def run(args, *, env, **kwargs):
        leak.parent.mkdir(parents=True, exist_ok=True)
        leak.write_text(json.dumps({"apiKey": marker}))
        return subprocess.CompletedProcess(args, 0, "{}", "")

    monkeypatch.setattr(op, "_run_turn", run)
    with pytest.raises(op.ProfileError) as refused:
        profile.run("agent", "--message", "hi")
    assert marker not in str(refused.value)
    assert "REQUESTY_API_KEY" in str(refused.value)
    leak.write_text("{}")
    clean = subprocess.CompletedProcess(["openclaw"], 0, "{}", "")
    monkeypatch.setattr(op, "_run_turn", lambda args, **kwargs: clean)
    assert profile.run("agent", "--message", "hi") is clean


def hosted_profile(tmp_path, monkeypatch):
    marker = uuid4().hex
    monkeypatch.setenv("REQUESTY_API_KEY", marker)
    profile = make_profile(tmp_path)
    profile.model = op.requesty_route(MODEL)
    profile.build()
    return profile, marker


def test_a_timed_out_turn_is_still_scanned_and_drops_its_output(tmp_path, monkeypatch):
    profile, marker = hosted_profile(tmp_path, monkeypatch)
    leak = profile.dir / "state.json"

    def run(args, *, env, timeout, **kwargs):
        leak.write_text(marker)
        raise subprocess.TimeoutExpired(args, timeout, output=marker, stderr=marker)

    monkeypatch.setattr(op, "_run_turn", run)
    with pytest.raises(op.ProfileError, match="REQUESTY_API_KEY was found") as refused:
        profile.run("agent", timeout=1)
    assert marker not in str(refused.value)
    leak.write_text("{}")

    def quiet(args, *, timeout, **kwargs):
        raise subprocess.TimeoutExpired(args, timeout, output=marker, stderr=marker)

    monkeypatch.setattr(op, "_run_turn", quiet)
    with pytest.raises(subprocess.TimeoutExpired) as timed_out:
        profile.run("agent", timeout=1)
    assert timed_out.value.output is None and timed_out.value.stderr is None


def test_the_scan_finds_a_key_split_across_read_chunks(tmp_path, monkeypatch):
    profile, marker = hosted_profile(tmp_path, monkeypatch)
    big = profile.dir / "history.sqlite"
    big.write_bytes(b"x" * (op._SCAN_CHUNK - 5) + marker.encode() + b"x" * 100)
    assert op._holds(profile.dir, marker.encode())
    big.write_bytes(b"x" * (3 * op._SCAN_CHUNK))
    assert not op._holds(profile.dir, marker.encode())


def test_the_scan_skips_links_and_sockets_but_not_unreadable_folders(tmp_path, monkeypatch):
    profile, marker = hosted_profile(tmp_path, monkeypatch)
    outside = tmp_path / "outside.txt"
    outside.write_text(marker)
    (profile.dir / "link.txt").symlink_to(outside)
    (profile.dir / "linked-dir").symlink_to(tmp_path, target_is_directory=True)
    monkeypatch.chdir(profile.dir)  # Socket paths are short; bind by a relative name.
    with socket.socket(socket.AF_UNIX) as server:
        server.bind("gw.sock")
        assert (profile.dir / "gw.sock").is_socket()
        assert not op._holds(profile.dir, marker.encode())
    hidden = profile.dir / f"secret-{marker}"
    hidden.mkdir()
    (hidden / "kept.json").write_text("{}")
    hidden.chmod(0)
    try:
        with pytest.raises(op.ProfileError) as refused:
            op._holds(profile.dir, marker.encode())
    finally:
        hidden.chmod(0o700)
    assert str(refused.value) == op._SCAN_FAILED
    assert refused.value.__suppress_context__


def test_live_profile_tags_requests_for_its_attempt(tmp_path, monkeypatch):
    monkeypatch.setenv("REQUESTY_API_KEY", uuid4().hex)
    profile = make_profile(tmp_path, proxy_port=18192, name="helper-2")
    profile.model = op.requesty_route(MODEL)
    cfg = json.loads((profile.build() / "openclaw.json").read_text())
    provider = cfg["models"]["providers"]["requesty"]
    assert provider["headers"] == {"X-Workshop-Helper": "helper-2"}
