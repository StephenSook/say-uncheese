"""Keep the live job and its failure evidence on every policy change."""

from pathlib import Path

import yaml


def test_policy_job():
    workflow = yaml.load(
        Path(".github/workflows/e2e-openshell.yml").read_text(), Loader=yaml.BaseLoader
    )
    triggers = workflow["on"]
    assert triggers["push"]["branches"] == ["main"]
    for event in ("push", "pull_request"):
        assert "paths" not in triggers[event]
    job = workflow["jobs"]["openshell-egress"]
    assert job["permissions"] == {"contents": "read"}
    assert int(job["timeout-minutes"]) > 0
    commands = [step.get("run", "") for step in job["steps"]]
    assert any("scripts/install_openshell.sh" in command for command in commands)
    command = (
        "SAY_UNCHEESE_LIVE=1 .venv/bin/python -B -m pytest -m live -q "
        "tests/egress tests/live/test_landlock_control.py tests/live/test_deny_rule.py "
        "tests/live/test_placeholder.py"
    )
    assert command in commands
    assert command in Path("Makefile").read_text().split("ci-local:", 1)[1].split("guard-tests:")[0]
    upload = job["steps"][-1]
    assert upload["uses"].startswith("actions/upload-artifact@")
    assert upload["if"] == "always()"
    assert upload["with"]["path"] == "evidence/egress/"
    assert upload["with"]["if-no-files-found"] == "error"


def test_hosts_step_waits_for_the_resolver_cache():
    # systemd-resolved re-reads /etc/hosts only after a short recheck interval, so a
    # query right after the write can miss the new name (main run 50990439932).
    workflow = yaml.load(
        Path(".github/workflows/e2e-openshell.yml").read_text(), Loader=yaml.BaseLoader
    )
    steps = workflow["jobs"]["openshell-egress"]["steps"]
    [step] = [s for s in steps if "other.test" in s.get("run", "")]
    run = step["run"]
    assert 'sudo tee -a /etc/hosts <<< "$bridge other.test"' in run
    # A bounded retry, then one final query whose exit code fails the step.
    assert "for i in $(seq 1 10); do" in run
    assert "resolvectl query --type=A other.test > /dev/null && break" in run
    assert "sleep 1" in run
    assert run.rstrip().endswith("resolvectl query --type=A other.test")
    assert "while" not in run
