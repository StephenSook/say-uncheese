"""Boot one real OpenShell gateway plus the reference sandbox, then tear it all down.

Live: needs Docker and the pinned OpenShell binaries. Run with
    SAY_UNCHEESE_LIVE=1 .venv/bin/python -B -m pytest -q tests/broker/test_gateway_boot.py -m live
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from services.broker.gateway import GATEWAY_SETTINGS, Gateway

ROOT = Path(__file__).resolve().parents[2]
IMAGE = "say-uncheese-sandbox:dev"
DENIED_URL = "https://example.com/"

pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def image() -> str:
    out = subprocess.run(
        ["docker", "build", "-q", "-t", IMAGE, str(ROOT / "sandbox")],
        capture_output=True, text=True, timeout=900, check=False,
    )  # fmt: skip
    assert out.returncode == 0, f"docker build failed: {out.stderr[-500:]}"
    return IMAGE


def setting_value(text: str, key: str) -> str | None:
    """Find `key` in `openshell settings get --global` output and return its value."""
    for line in text.splitlines():
        if key in line:
            rest = line.split(key, 1)[1]
            for tok in rest.replace("=", " ").replace(":", " ").split():
                return tok.strip("'\"")
    return None


def assert_settings_removed(report):
    assert report.get("settings_after_returncode") == 0, report
    after = report.get("settings_after")
    assert isinstance(after, str) and after.strip(), "settings get returned no output"
    for line in after.splitlines():
        for key in GATEWAY_SETTINGS:
            if key in line:
                value = setting_value(line, key)
                assert value and value.lower() in {"unset", "<unset>", "(unset)"}, (
                    f"{key} still present after teardown: {line}"
                )


def test_boot_reference_sandbox_and_teardown(image, tmp_path):
    evidence = tmp_path / "evidence"
    gw = Gateway(port=17691, name=f"su-gw-{os.getpid()}", evidence=evidence)
    report: dict = {}
    try:
        gw.start()

        settings = gw.global_settings()
        (evidence / "settings-global.txt").write_text(settings)
        for key, want in GATEWAY_SETTINGS.items():
            assert setting_value(settings, key) == want, f"{key} not {want} at gateway scope"

        gw.create_sandbox("su-ref", image, ROOT / "policy/reference.yaml")
        probe = (
            "import urllib.request\n"
            "try:\n"
            f"    urllib.request.urlopen({DENIED_URL!r}, timeout=10)\n"
            "    print('PROBE REACHED')\n"
            "except Exception as e:\n"
            "    print('PROBE BLOCKED', type(e).__name__)\n"
        )
        out = gw.exec("su-ref", "python3", "-c", probe)
        (evidence / "probe.txt").write_text(out.stdout + out.stderr)
        assert "PROBE BLOCKED" in out.stdout, "a host outside the policy was reachable"

        def shorthand_deny(text: str) -> bool:
            return any(
                "NET:OPEN" in line and "DENIED" in line and "example.com" in line
                for line in text.splitlines()
            )

        def json_denies(evs: list[dict]) -> list[dict]:
            return [e for e in evs if "example.com" in json.dumps(e)]

        # The supervisor picks up ocsf_json_enabled on its next poll (about 10 s), and
        # its log lines reach the gateway's stream a little after its own stderr.
        logs, events = "", []
        for _ in range(15):
            logs = gw.logs("su-ref")
            events = gw.supervisor_ocsf_events("su-ref")
            if shorthand_deny(logs) and json_denies(events):
                break
            subprocess.run(["sleep", "3"], check=False)
        (evidence / "sandbox-logs.txt").write_text(logs)
        (evidence / "supervisor-ocsf.jsonl").write_text(
            "".join(json.dumps(e, sort_keys=True) + "\n" for e in events)
        )
        assert shorthand_deny(logs), "no OCSF shorthand deny line for the blocked host"
        denied = json_denies(events)
        assert denied, "no full OCSF JSON event for the blocked host in the supervisor's stderr"
        net_denies = [
            e for e in denied if e.get("class_uid") == 4001 and e.get("action") == "Denied"
        ]
        assert net_denies, "no Network Activity (4001) Denied event for the blocked host"
        assert all(e.get("disposition") == "Blocked" for e in net_denies), net_denies[:1]

        gw_events = gw.gateway_ocsf_events()
        assert any("ocsf_json_enabled" in json.dumps(e) for e in gw_events), (
            "the gateway JSONL has no record of the settings change"
        )
    finally:
        report = gw.stop()
        (tmp_path / "teardown.json").write_text(json.dumps(report, indent=2, default=str))

    assert report["sandboxes_deleted"] == ["su-ref"], report
    assert sorted(report["settings_deleted"]) == sorted(GATEWAY_SETTINGS), report
    assert_settings_removed(report)
    assert report["errors"] == [], report
    assert report["gateway_exit"] is not None, "gateway still running"
    assert report["state_removed"] is True
    assert gw.leftover_containers() == [], "a sandbox container outlived the teardown"
