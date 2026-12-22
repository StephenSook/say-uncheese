"""Run OpenShell's own offline policy lint on every policy file we ship.

Our scripts/policy_lint.py checks house rules. This checks the same files with OpenShell's
parser and validator (`openshell policy lint <file>`, no gateway needed), plus one take-back
replacement built by the code the server runs, plus a planted invalid policy that must be
refused. If the linter accepts the planted file, the run fails: a check that passes everything
proves nothing.

Usage: .venv/bin/python -B scripts/openshell_lint.py --openshell <path to openshell>
"""

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

VALID = "Policy is valid (offline)"
SHIPPED = (
    "policy/helper.base.yaml",
    "policy/reference.yaml",
    "policy/smoke.yaml",
    "policy/boundary/no-photo.yaml",
)
# No version line: OpenShell 0.1.12's own lint test refuses this shape.
INVALID = "process: {}\n"


def replacement(folder: Path) -> Path:
    """The policy the server pushes when a picture is taken back, for one withdrawn path."""
    from services.broker.deny_rule import replacement_policy
    from services.evidence.collector import WORKER

    base = yaml.safe_load((ROOT / "policy/helper.base.yaml").read_bytes())
    rule = dict(host="pictures.example.test", port=443, method="GET", path="/p/A_" + "x" * 20)
    path = folder / "replacement.yaml"
    path.write_bytes(replacement_policy(base, "pictures.example.test", WORKER, [rule]))
    return path


def lint(binary: Path, file: Path):
    try:
        out = subprocess.run(
            [str(binary), "policy", "lint", str(file)],
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"could not run: {type(exc).__name__}"
    ok = out.returncode == 0 and VALID in out.stdout
    detail = (out.stdout + out.stderr).strip().splitlines()
    return ok, f"exit {out.returncode}: {detail[-1] if detail else 'no output'}"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--openshell", required=True, type=Path)
    binary = parser.parse_args(argv).openshell
    problems, valid = [], 0
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        files = [(name, ROOT / name) for name in SHIPPED]
        files.append(("built take-back replacement", replacement(folder)))
        for label, path in files:
            ok, detail = lint(binary, path)
            if ok:
                valid += 1
                print(f"valid {label}")
            else:
                problems.append(label)
                print(f"FAIL {label} ({detail})")
        planted = folder / "invalid.yaml"
        planted.write_text(INVALID)
        accepted, detail = lint(binary, planted)
        refused = 0
        if accepted:
            problems.append("control")
            print("FAIL control: the planted invalid policy was accepted")
        elif detail.startswith("exit 0") or detail.startswith("could not run"):
            problems.append("control")
            print(f"FAIL control: no refusal from the linter ({detail})")
        else:
            refused = 1
            print("refused planted invalid policy")
    if problems or valid != len(files):
        print(f"openshell_lint: FAILED, {valid} valid, {refused} refused, problems: {problems}")
        return 1
    print(f"openshell_lint: OK, {valid} valid, {refused} refused")
    return 0


if __name__ == "__main__":
    sys.exit(main())
