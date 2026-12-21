import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path("scripts/stills.py").resolve()
PUBLIC = ["landing", "judge", "stopped", "blocked", "cards"]
VISIT = ["drawing", "waiting", "approvals", "take-back", "result", "receipt"]


def check(folder):
    return subprocess.run(
        [sys.executable, "-I", SCRIPT, "--check", folder], capture_output=True, text=True
    )


@pytest.mark.parametrize("visit", [False, True])
def test_index(tmp_path, visit):
    rows = []
    index = {"origin": "https://workshop.test", "build": "sample", "visit": visit, "screens": rows}
    path = tmp_path / "index.json"
    for name in PUBLIC + (VISIT if visit else []):
        for width in (390, 1440):
            file = tmp_path / f"{name}-{width}.png"
            data = b"\x89PNG\r\n\x1a\n" + file.name.encode()
            file.write_bytes(data)
            rows.append(
                dict(
                    screen=name,
                    width=width,
                    file=file.name,
                    sha256=hashlib.sha256(data).hexdigest(),
                )
            )
    path.write_text(json.dumps(index))
    passed = check(tmp_path)
    assert passed.returncode == 0, passed.stderr
    assert f"{len(rows)} stills" in passed.stdout
    for broken in [
        {**index, "screens": rows[:-1]},
        {**index, "screens": rows[:-1] + [rows[0]]},
        {**index, "build": " "},
        {**index, "origin": ""},
    ]:
        path.write_text(json.dumps(broken))
        assert check(tmp_path).returncode == 1
    path.write_text(json.dumps(index))
    file.write_bytes(data + b"changed")
    assert check(tmp_path).returncode == 1
    file.unlink()
    assert check(tmp_path).returncode == 1


def test_an_output_folder_in_the_repo_must_be_ignored(tmp_path):
    out = SCRIPT.parents[1] / "docs" / f"stills-{tmp_path.name}"
    try:
        result = subprocess.run(
            [sys.executable, "-I", SCRIPT, "--origin", "https://workshop.test", "--out", out],
            capture_output=True,
            text=True,
        )
        assert result.returncode != 0 and "git ignores" in result.stderr
        assert not out.exists()
    finally:
        if out.is_dir() and not any(out.iterdir()):
            out.rmdir()
