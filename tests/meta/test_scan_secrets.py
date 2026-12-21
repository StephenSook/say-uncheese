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
    (root / "card.wasm").write_bytes(b"\0asm\x01\0\0\x01")
    (root / "notes.txt").write_text("text beside a binary\n")
    git(root, "add", "card.wasm", "notes.txt")
    git(root, "commit", "-q", "-m", "mixed")
    return root


def scan(repo, scanned):
    # Real gitleaks counts only commits with a text change: a binary-only commit
    # reports "0 commits scanned" (checked with gitleaks 8.30.1).
    fake = repo.parent / "gitleaks"
    lines = [f'echo "INF {scanned} commits scanned."', 'echo "INF no leaks found"']
    fake.write_text("#!/bin/sh\n" + "\n".join(lines) + "\n")
    fake.chmod(0o755)
    env = dict(os.environ, GITLEAKS=str(fake))
    return subprocess.run(
        ["bash", str(repo / SCRIPT)], env=env, capture_output=True, text=True, timeout=30
    )


def test_binary_only_commits_are_not_expected(repo):
    result = scan(repo, 2)
    assert result.returncode == 0, result.stdout
    assert "gitleaks scanned 2 of 2 commits with a text change" in result.stdout
    assert "1 binary-only" in result.stdout


@pytest.mark.parametrize("scanned", [0, 1, 3])
def test_any_other_count_fails(repo, scanned):
    assert scan(repo, scanned).returncode == 1
