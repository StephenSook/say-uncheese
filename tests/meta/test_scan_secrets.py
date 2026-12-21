"""Run the secret scan wrapper on a small repository with a fake gitleaks."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path("scripts/scan_secrets.sh")


def git(repo, *args):
    subprocess.run(
        ["git", "-c", "user.name=fixture", "-c", "user.email=", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPT, root / SCRIPT)
    git(root, "init", "-q")
    git(root, "add", "scripts")
    git(root, "commit", "-q", "-m", "text")
    (root / "card.wasm").write_bytes(b"\0asm\x01\0\0\0")
    git(root, "add", "card.wasm")
    git(root, "commit", "-q", "-m", "binary only")
    # A text file that .gitattributes marks binary. Without --text, git gives no patch.
    (root / ".gitattributes").write_text("*.cfg binary\n")
    (root / "app.cfg").write_text("setting = 1\n")
    git(root, "add", ".gitattributes", "app.cfg")
    git(root, "commit", "-q", "-m", "marked binary")
    git(root, "commit", "-q", "--allow-empty", "-m", "changes nothing")
    return root


def scan(repo, scanned):
    # Real gitleaks 8.30.1 counts a commit only when it reads a patch for it.
    args = repo.parent / "args"
    fake = repo.parent / "gitleaks"
    lines = [
        f'printf "%s\\n" "$@" > {args}',
        f'echo "INF {scanned} commits scanned."',
        'echo "INF no leaks found"',
    ]
    fake.write_text("#!/bin/sh\n" + "\n".join(lines) + "\n")
    fake.chmod(0o755)
    env = dict(os.environ, GITLEAKS=str(fake))
    result = subprocess.run(
        ["bash", str(repo / SCRIPT)], env=env, capture_output=True, text=True, timeout=30
    )
    return result, args.read_text().splitlines()


def test_every_commit_that_changes_a_file_is_expected(repo):
    result, args = scan(repo, 3)
    assert result.returncode == 0, result.stdout
    assert "gitleaks scanned 3 of 3 commits that change a file" in result.stdout
    assert "--log-opts=--all --text" in args


@pytest.mark.parametrize("scanned", [0, 1, 2, 4])
def test_any_other_count_fails(repo, scanned):
    assert scan(repo, scanned)[0].returncode == 1
