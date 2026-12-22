"""scripts/openshell_lint.py runs OpenShell's own offline lint on every policy we ship."""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/openshell_lint.py"
VALID = "Policy is valid (offline)"
SHIPPED = (
    "policy/helper.base.yaml",
    "policy/reference.yaml",
    "policy/smoke.yaml",
    "policy/boundary/no-photo.yaml",
)


def fake(tmp_path, body: str) -> Path:
    """A stand-in for the openshell binary: `policy lint <file>` runs `body` with $f set."""
    path = tmp_path / "openshell"
    path.write_text(
        "#!/bin/sh\n"
        '[ "$1" = policy ] && [ "$2" = lint ] && [ -f "$3" ] || exit 64\n'
        'f="$3"\n' + body + "\n"
    )
    path.chmod(0o755)
    return path


def run(binary: Path):
    return subprocess.run(
        [sys.executable, "-B", str(SCRIPT), "--openshell", str(binary)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
    )


# Valid unless the file is the planted control, which has no version line.
LINTER = (
    f"grep -q '^version:' \"$f\" && {{ echo '{VALID}'; exit 0; }}; "
    "echo 'missing version' >&2; exit 1"
)


def test_every_shipped_policy_and_a_built_replacement_pass(tmp_path):
    result = run(fake(tmp_path, LINTER))
    assert result.returncode == 0, result.stdout + result.stderr
    lines = result.stdout.splitlines()
    for name in SHIPPED:
        assert f"valid {name}" in lines
    assert "valid built take-back replacement" in lines
    assert "refused planted invalid policy" in lines
    assert lines[-1] == "openshell_lint: OK, 5 valid, 1 refused"


def test_one_failing_policy_fails_the_run(tmp_path):
    body = 'case "$f" in *reference.yaml) echo bad >&2; exit 1;; esac\n' + LINTER
    result = run(fake(tmp_path, body))
    assert result.returncode == 1
    assert "FAIL policy/reference.yaml" in result.stdout


def test_exit_zero_without_the_valid_line_fails(tmp_path):
    result = run(fake(tmp_path, "grep -q '^version:' \"$f\" && exit 0; exit 1"))
    assert result.returncode == 1
    assert "FAIL" in result.stdout


def test_a_linter_that_accepts_everything_fails_the_control(tmp_path):
    result = run(fake(tmp_path, f"echo '{VALID}'; exit 0"))
    assert result.returncode == 1
    assert "control: the planted invalid policy was accepted" in result.stdout


def test_a_missing_binary_fails(tmp_path):
    result = run(tmp_path / "absent")
    assert result.returncode == 1


@pytest.mark.parametrize("name", ["helper.base.yaml", "reference.yaml", "smoke.yaml"])
def test_the_shipped_list_matches_the_policy_folder(name):
    # A new sandbox policy must be added to the lint list, or this floor is wrong.
    shipped = sorted(p.name for p in (ROOT / "policy").glob("*.yaml"))
    assert shipped == ["helper.base.yaml", "reference.yaml", "smoke.yaml"]
    assert name in shipped
