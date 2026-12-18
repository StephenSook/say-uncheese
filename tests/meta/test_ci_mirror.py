"""Exercise both sides of the local CI contract without starting services."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("ci", "local", "error"),
    [
        ("check", "check", ""),
        ("check", "other", "missing"),
        ("check", "echo check", "missing"),
        ("check | tail", "check | tail", "pipeline"),
        ("check", "check\n\tother | tail", "pipeline"),
        ("check | tail # pipe-ok: logs", "check | tail # pipe-ok: logs", "pipeline"),
        ("echo ok | cat # pipe-ok: display", "echo ok | cat # pipe-ok: display", ""),
        ("check", "check || true", "missing"),
        ("check", 'check\n\tvalue="$$(other | tail)"', "pipeline"),
        ("check", "check\n\techo ok | cat", "pipeline"),
        ("check", "check\n\tprintf '%s' 'a|b'", ""),
    ],
)
def test_mirror(tmp_path, ci, local, error):
    workflow = tmp_path / ".github/workflows"
    workflow.mkdir(parents=True)
    (workflow / "ci.yml").write_text(
        f"jobs:\n  custom:\n    steps:\n      - run: |\n          {ci}\n"
    )
    (tmp_path / "Makefile").write_text(f"ci-local:\n\t{local}\nother:\n\tcheck\n")
    result = subprocess.run(
        [sys.executable, "-B", Path("scripts/check_ci_mirror.py").resolve()],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode == bool(error), result.stderr
    assert error in result.stderr


def test_preflight(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    script = scripts / "preflight.sh"
    shutil.copy("scripts/preflight.sh", script)
    shutil.copy("scripts/openshell.lock", scripts)
    pins = Path("versions.lock").read_text()
    (tmp_path / "versions.lock").write_text(pins)
    for line in pins.splitlines():
        name, version = line.split("=")
        binary = tmp_path / {"rust": "rustc"}.get(name, name)
        binary.write_text(f"#!/usr/bin/env bash\necho '{name} {version}'\n")
        binary.chmod(0o755)

    def run():
        return subprocess.run(
            ["bash", script],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            env={"PATH": f"{tmp_path}:{os.environ['PATH']}"},
        )

    first = run()
    assert first.returncode == 0, first.stdout + first.stderr
    (tmp_path / "node").write_text("#!/usr/bin/env bash\necho v0.0.0\n")
    assert run().returncode == 1
    (tmp_path / "node").unlink()
    (tmp_path / "versions.lock").write_text("")
    assert run().returncode == 1
