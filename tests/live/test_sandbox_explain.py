"""LP09 live: the helper profile runs every session in its own OpenShell sandbox.

Needs Docker, the pinned OpenShell, the pinned OpenClaw with its OpenShell plugin, and a
local model (Ollama, granite4:small-h by default). Run:
    SAY_UNCHEESE_LIVE=1 pytest tests/live/test_sandbox_explain.py -m live
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from services.broker.gateway import Gateway
from services.broker.openclaw_profile import DENIED, SANDBOX_TOOLS, HelperProfile, ollama_route

pytestmark = pytest.mark.live

REPO = Path(__file__).resolve().parents[2]
IMAGE = "say-uncheese-sandbox:dev"
MODEL = os.environ.get("SAY_UNCHEESE_LOCAL_MODEL", "granite4:small-h")
SESSIONS = {"a": "agent:main:helper-a", "b": "agent:main:helper-b"}


@pytest.fixture(scope="module")
def image() -> str:
    subprocess.run(
        ["docker", "build", "-q", "-t", IMAGE, str(REPO / "sandbox")],
        check=True, capture_output=True, text=True, timeout=900,
    )  # fmt: skip
    return IMAGE


@pytest.fixture(scope="module")
def helpers(image, tmp_path_factory):
    evidence = tmp_path_factory.mktemp("lp09")
    gw = Gateway(name="su-lp09", evidence=evidence / "gateway")
    gw.start()
    prof = HelperProfile(
        gateway=gw,
        model=ollama_route(MODEL),
        image=image,
        base_policy=REPO / "policy/helper.base.yaml",
    )
    try:
        prof.build()
        yield prof, gw, evidence
    finally:
        try:
            for names in prof.sandboxes().values():
                gw.sandboxes.extend(n for n in names if n not in gw.sandboxes)
        except Exception:  # noqa: BLE001 - teardown must still run
            pass
        report = gw.stop()
        (evidence / "teardown.json").write_text(json.dumps(report, indent=2, default=str))
        assert not report["errors"], report["errors"]
        assert not gw.leftover_containers()


def test_profile_validates(helpers):
    prof, _, _ = helpers
    out = prof.run("config", "validate", timeout=120)
    assert out.returncode == 0, out.stderr[-600:]


def test_explain_shows_openshell_and_the_tool_wall(helpers):
    prof, _, evidence = helpers
    for key, session in SESSIONS.items():
        ex = prof.explain(session)
        (evidence / f"explain-{key}.json").write_text(json.dumps(ex, indent=2))
        sb = ex["sandbox"]
        assert (sb["mode"], sb["scope"], sb["backend"]) == ("all", "session", "openshell")
        assert sb["sessionIsSandboxed"] is True
        # The sandbox gate lists view_image as an implicit companion of read. The
        # global deny removes it from what the model is offered; the agent-turn test
        # proves that from the offered list.
        allowed = set(sb["tools"]["allow"])
        assert allowed - {"view_image"} == set(SANDBOX_TOOLS), allowed
        for tool in ("web_fetch", "web_search", "browser", "secrets", "sessions_send"):
            assert tool not in allowed, tool
        assert "github_publish" not in allowed
        assert ex["elevated"]["enabled"] is False, ex["elevated"]


def test_each_helper_gets_its_own_sandbox_and_policy(helpers):
    prof, gw, evidence = helpers
    replies = {}
    for key, session in SESSIONS.items():
        # The sandbox's hostname cannot be guessed from the prompt, so a matching
        # reply proves the command ran there.
        r = prof.agent_turn(
            session,
            "Use the exec tool to run exactly this command: cat /proc/sys/kernel/hostname\n"
            "Then reply with only the command output.\n",
        )
        (evidence / f"agent-{key}.json").write_text(r.stdout)
        assert r.returncode == 0, r.stderr[-800:]
        reply = json.loads(r.stdout)
        meta = reply["meta"]
        offered = [e["name"] for e in meta["systemPromptReport"]["tools"]["entries"]]
        assert sorted(offered) == sorted(SANDBOX_TOOLS), offered
        used = meta["toolSummary"]
        assert used["calls"] >= 1 and "exec" in used["tools"] and used["failures"] == 0, used
        replies[key] = " ".join(p.get("text") or "" for p in reply["payloads"]).strip()
    found = prof.sandboxes()
    for session in SESSIONS.values():
        assert len(found.get(session, [])) == 1, found
    a, b = found[SESSIONS["a"]][0], found[SESSIONS["b"]][0]
    assert a != b
    gw.sandboxes.extend(n for n in (a, b) if n not in gw.sandboxes)
    for key, name in (("a", a), ("b", b)):
        host = gw.exec(name, "cat", "/proc/sys/kernel/hostname")
        assert host.returncode == 0, host.stderr[-300:]
        assert replies[key] == host.stdout.strip(), (replies[key], host.stdout)

    pushed = gw.run(
        "policy", "set", a, "--policy", str(REPO / "policy/reference.yaml"),
        "--yes", "--wait", "--timeout", "120", check=False, timeout=180,
    )  # fmt: skip
    assert pushed.returncode == 0, pushed.stderr[-400:]
    full = {n: gw.run("policy", "get", n, "--full").stdout for n in (a, b)}
    for n, text in full.items():
        (evidence / f"policy-{n}.txt").write_text(text)
    assert "reference_health" in full[a]
    assert "reference_health" not in full[b] and full[b].strip()
    assert DENIED
