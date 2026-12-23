"""Check the tool table offline. SHAPED FROM PARSER, NOT A CAPTURE."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/tool_table.py"
EXPECTED = """# Where each helper tool runs

OpenClaw assigns `agent:main:helper-1` to one OpenShell sandbox. It disables elevated execution.

| Helper tool | Runs in | Backend | Scope | Policy |
| --- | --- | --- | --- | --- |
| `exec` | OpenShell sandbox | `openshell` | `session` | `tools.sandbox.tools.allow` |
| `read` | OpenShell sandbox | `openshell` | `session` | `tools.sandbox.tools.allow` |
| `write` | OpenShell sandbox | `openshell` | `session` | `tools.sandbox.tools.allow` |
| `ls` | OpenShell sandbox | `openshell` | `session` | `tools.sandbox.tools.allow` |

The [helper profile](../openclaw/profile/config.json5.tmpl) denies `view_image`.
The [base policy](../policy/helper.base.yaml) limits file and network access.

The [session settings](../evidence/tools/explain.json) and
[sandbox list](../evidence/tools/list.json) show the configuration.
They do not trace individual calls.
"""


@pytest.fixture
def captures(tmp_path):
    # SHAPED FROM PARSER, NOT A CAPTURE. See tests/live/test_sandbox_explain.py
    # and HelperProfile.sandboxes in services/broker/openclaw_profile.py.
    explain = {
        "sandbox": {
            "mode": "all",
            "scope": "session",
            "backend": "openshell",
            "sessionIsSandboxed": True,
            "tools": {"allow": ["ls", "exec", "view_image", "write", "read"]},
        },
        "elevated": {"enabled": False},
    }
    box = {
        "backendId": "openshell",
        "sessionKey": "agent:main:helper-1:workspace:1",
        "containerName": "box-1",
    }
    listing = {
        "containers": [
            box,
            box,
            dict(box, backendId="docker", containerName="other"),
            dict(box, sessionKey="agent:main:helper-2", containerName="box-2"),
        ]
    }
    (tmp_path / "explain.json").write_text(json.dumps(explain))
    (tmp_path / "list.json").write_text(json.dumps(listing))
    return tmp_path


def generate(folder, *args):
    return subprocess.run(
        [sys.executable, "-I", SCRIPT, "--inputs", folder, "--output", folder / "page.md", *args],
        capture_output=True,
        text=True,
    )


def test_table_and_hand_edit(captures):
    page = captures / "page.md"
    missing = generate(captures, "--check")
    assert missing.returncode == 1 and "missing" in missing.stderr
    assert not page.exists()
    result = generate(captures)
    assert result.returncode == 0, result.stderr
    assert page.read_bytes() == EXPECTED.encode()
    assert generate(captures, "--check").returncode == 0
    edited = EXPECTED.replace("| `exec` | OpenShell sandbox |", "| `exec` | host |")
    page.write_text(edited)
    result = generate(captures, "--check")
    assert result.returncode == 1 and "stale" in result.stderr
    assert page.read_text() == edited
    assert generate(captures).returncode == 0
    assert generate(captures, "--check").returncode == 0


def test_missing_captures(tmp_path):
    result = generate(tmp_path)
    assert result.returncode == 1
    assert "sandbox explain --session agent:main:helper-1 --json" in result.stderr
    assert "sandbox list --json" in result.stderr
    assert not (tmp_path / "page.md").exists()


def test_fixture_needs_separate_output(captures):
    result = subprocess.run(
        [sys.executable, "-I", SCRIPT, "--inputs", captures, "--check"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1 and "separate --output" in result.stderr


@pytest.mark.parametrize(
    ("file", "break_input"),
    [
        ("explain", lambda d: d["sandbox"].update(mode="off")),
        ("explain", lambda d: d["sandbox"].update(scope="shared")),
        ("explain", lambda d: d["sandbox"].update(backend="docker")),
        ("explain", lambda d: d["sandbox"].update(sessionIsSandboxed=False)),
        ("explain", lambda d: d["sandbox"]["tools"].update(allow=[])),
        ("explain", lambda d: d["sandbox"]["tools"]["allow"].append("browser")),
        ("explain", lambda d: d["elevated"].update(enabled=True)),
        ("list", lambda d: d.update(containers=d["containers"][2:])),
        ("list", lambda d: d["containers"][0].update(containerName="second-box")),
        ("list", lambda d: d["containers"][0].update(containerName="")),
        ("list", lambda d: d.update(containers={})),
        ("list", lambda d: d.update(containers=[])),
    ],
)
def test_bad_capture_keeps_page(captures, file, break_input):
    assert generate(captures).returncode == 0
    path = captures / f"{file}.json"
    original = path.read_bytes()
    data = json.loads(original)
    break_input(data)
    path.write_text(json.dumps(data))
    result = generate(captures)
    assert result.returncode == 1 and "CANNOT VERIFY" in result.stderr
    assert (captures / "page.md").read_bytes() == EXPECTED.encode()
    path.write_bytes(original)
    assert generate(captures, "--check").returncode == 0
