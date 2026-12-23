"""Run the manual OpenClaw install step offline with a local package fixture."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scripts.plugin_package_check import pinned_openclaw


@pytest.mark.parametrize(
    ("override", "installed", "code"),
    [
        ("", None, 0),
        ("2026.12.18", "2026.12.18", 0),
        ("2026.1.2", "2026.1.3", 1),
        ("latest", None, 1),
        ("2026x12x18", None, 1),
        ("2026.12.123", None, 1),
        ("2026.12.18\n", None, 1),
    ],
)
def test_manual_openclaw_version(tmp_path, override, installed, code):
    workflow = yaml.safe_load(Path(".github/workflows/openshell-live.yml").read_text())
    config = workflow[True]["workflow_dispatch"]["inputs"]["openclaw_version"]
    assert config["type"] == "string" and config["default"] == "" and not config["required"]
    steps = workflow["jobs"]["paired"]["steps"]
    (step,) = [s for s in steps if "npm install" in s.get("run", "")]
    assert step["if"] == "matrix.path == 'agent-draft-request'"
    assert step["env"]["OPENCLAW_OVERRIDE"] == "${{ inputs.openclaw_version }}"
    assert "${{" not in step["run"]

    host = tmp_path / ".local/opt/openclaw"
    package = host / "lib/node_modules/openclaw/package.json"
    package.parent.mkdir(parents=True)
    actual = installed or pinned_openclaw()
    package.write_text(json.dumps({"version": actual}))
    summary = tmp_path / "summary"
    record = tmp_path / "evidence/openshell-live/openclaw-version.txt"
    # Capture the install arguments and stop before the plugin download.
    stubs = 'npm() { printf "%s\\n" "$@" > "$HOME/args"; }\ncurl() { exit 0; }\n'
    result = subprocess.run(
        ["/bin/bash", "-ec", stubs + step["run"]],
        env={
            "PATH": f"{Path(sys.executable).parent}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "RUNNER_TEMP": str(tmp_path),
            "GITHUB_STEP_SUMMARY": str(summary),
            "OPENCLAW_OVERRIDE": override,
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == code, result.stderr
    args = tmp_path / "args"
    if override and installed is None:
        assert not args.exists()
        return
    requested = override or pinned_openclaw()
    assert args.read_text().splitlines() == [
        "install",
        "-g",
        "--prefix",
        str(host),
        f"openclaw@{requested}",
    ]
    for output in (summary, record):
        text = output.read_text()
        assert actual in text and ("override" if override else "pin") in text
