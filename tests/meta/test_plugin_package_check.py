"""OC08: the gates in scripts/plugin_package_check.py, on recorded tool output shapes."""

import copy
import json
import re
from pathlib import Path

import pytest

from scripts import plugin_package_check as gate

REPO = Path(__file__).resolve().parents[2]
COMMIT = "3df373687d89811ae0d23f5ac053c74aa6630bb5"
VALIDATE = {
    "generatedAt": "deterministic",
    "targetOpenClaw": {"version": "2026.12.14", "status": "ok"},
    "status": "pass",
    "summary": {
        "breakageCount": 0,
        "warningCount": 0,
        "deprecationWarningCount": 0,
        "issueCount": 0,
    },
    "fixtures": [{"id": "say-uncheese", "status": "ok"}],
    "issues": [],
}
PREVIEW = {
    "source": f"github:StephenSook/say-uncheese@{COMMIT}:openclaw/plugin",
    "name": "say-uncheese",
    "displayName": "Say Uncheese",
    "family": "code-plugin",
    # The gate compares this to the plugin's package.json, so the fixture follows its version.
    "version": json.loads((REPO / "openclaw/plugin/package.json").read_text())["version"],
    "commit": COMMIT,
    "files": 8,
    "totalBytes": 7479,
}


def scan(issues=(), **changes):
    report = {
        "risk_assessment": {"score": 16, "recommendation": "SAFE"},
        "analysis_completeness": {"is_complete": True, "coverage_percent": 100.0},
        "execution_successful": True,
        "suppressed_count": 0,
        "issues": [
            {"id": rule, "severity": severity, "location": {"file": file, "start_line": line}}
            for rule, severity, file, line in issues
        ],
    }
    report.update(changes)
    return report


TRIAGE = {"findings": {"skills/make-card:AST4:make_card.py:59": "argument list, no shell"}}


def test_package_json_declares_the_pinned_openclaw():
    assert gate.main(["pin"]) == 0


@pytest.mark.parametrize(
    "path, value",
    [
        (("compat", "pluginApi"), "2026.12.14"),
        (("compat", "pluginApi"), ">=2026.12.13"),
        (("compat", "minGatewayVersion"), "2026.12.15"),
        (("build", "openclawVersion"), None),
    ],
)
def test_pin_rejects_a_missing_or_different_version(path, value):
    package = json.loads((REPO / "openclaw/plugin/package.json").read_text())
    block = package["openclaw"][path[0]]
    if value is None:
        del block[path[1]]
    else:
        block[path[1]] = value
    with pytest.raises(gate.Failed):
        gate.check_pin(package, gate.pinned_openclaw())


def test_pin_reads_one_version_from_provision():
    assert re.fullmatch(r"[0-9]{4}\.[0-9]+\.[0-9]+", gate.pinned_openclaw())


def test_validate_accepts_a_clean_inspection():
    gate.check_validate(copy.deepcopy(VALIDATE), "2026.12.14")


@pytest.mark.parametrize(
    "change",
    [
        lambda r: r.update(status="fail"),
        lambda r: r["summary"].update(warningCount=1),
        lambda r: r["summary"].update(breakageCount=1),
        lambda r: r["summary"].update(deprecationWarningCount=1),
        lambda r: r.update(issues=[{"code": "package-plugin-api-compat-missing"}]),
        lambda r: r["targetOpenClaw"].update(version="2026.12.17"),
        lambda r: r["targetOpenClaw"].update(status="missing"),
        lambda r: r.update(fixtures=[]),
        lambda r: r["fixtures"][0].update(status="error"),
    ],
)
def test_validate_rejects_any_finding_or_wrong_target(change):
    report = copy.deepcopy(VALIDATE)
    change(report)
    with pytest.raises(gate.Failed):
        gate.check_validate(report, "2026.12.14")


def test_dryrun_accepts_this_package_at_this_commit():
    gate.check_dryrun(dict(PREVIEW), COMMIT)


@pytest.mark.parametrize(
    "changes, commit",
    [
        ({"commit": "0" * 40}, COMMIT),
        ({"name": "other"}, COMMIT),
        ({"family": "bundle-plugin"}, COMMIT),
        ({"source": f"github:someone/fork@{COMMIT}:openclaw/plugin"}, COMMIT),
        ({"files": 0}, COMMIT),
        ({"totalBytes": 0}, COMMIT),
        ({"version": "9.9.9"}, COMMIT),
        ({}, "HEAD"),
    ],
)
def test_dryrun_rejects_another_package_commit_or_empty_upload(changes, commit):
    with pytest.raises(gate.Failed):
        gate.check_dryrun(dict(PREVIEW, **changes), commit)


def test_skills_pass_when_safe_and_every_finding_is_triaged():
    lines = gate.check_skills(
        {
            "skills/make-card": scan([("AST4", "MEDIUM", "make_card.py", 59)]),
            "plugin": scan(),
        },
        TRIAGE,
    )
    assert lines[0] == "plugin: SAFE, score 16/100, 0 finding(s)"
    assert "  MEDIUM skills/make-card:AST4:make_card.py:59: argument list, no shell" in lines


@pytest.mark.parametrize(
    "report, reason",
    [
        (scan([("AST4", "HIGH", "make_card.py", 59)]), "HIGH"),
        (scan([("AST4", "CRITICAL", "make_card.py", 59)]), "CRITICAL"),
        (scan([("AST4", "MEDIUM", "make_card.py", 60)]), "not triaged"),
        (scan([("AST4", "MEDIUM", "make_card.py", 59)], suppressed_count=1), "suppressed"),
        (scan(execution_successful=False), "did not finish"),
        (scan(analysis_completeness={"is_complete": False, "coverage_percent": 100.0}), "incom"),
        (scan(analysis_completeness={"is_complete": True, "coverage_percent": 99.0}), "coverage"),
        (scan(risk_assessment={"score": 40, "recommendation": "REVIEW"}), "not SAFE"),
    ],
)
def test_skills_fail_closed(report, reason):
    with pytest.raises(gate.Failed, match=reason):
        gate.check_skills({"skills/make-card": report}, TRIAGE)


def test_skills_reject_a_triage_entry_the_scan_no_longer_reports():
    with pytest.raises(gate.Failed, match="no longer reports"):
        gate.check_skills({"skills/make-card": scan()}, TRIAGE)


def test_committed_triage_has_a_reason_for_every_entry():
    triage = json.loads((REPO / "reports/skillspector-triage.json").read_text())
    assert triage["findings"]
    for key, reason in triage["findings"].items():
        assert re.fullmatch(r"[a-z/-]+:[A-Z]+[0-9]+:[^:]+:[0-9]+", key), key
        assert len(reason) > 40, key


def test_the_shell_script_pins_both_tools_exactly():
    script = (REPO / "scripts/plugin_package_check.sh").read_text()
    assert re.search(r"(?m)^CLAWHUB_VERSION=[0-9]+\.[0-9]+\.[0-9]+$", script)
    commit = re.search(r"(?m)^SKILLSPECTOR_COMMIT=([0-9a-f]{40}) ", script)
    assert commit
    report = (REPO / "reports/skillspector.txt").read_text()
    assert f"(commit {commit[1]})" in report.splitlines()[0]
