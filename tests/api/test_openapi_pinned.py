"""LP17b: the API schema is pinned by hash and its version tag never moves."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from scripts.check_api_version import main, problems

REPO = Path(__file__).resolve().parents[2]


def copy(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "schema").mkdir(parents=True)
    for name in ("openapi.json", "VERSION.json"):
        shutil.copy(REPO / "schema" / name, root / "schema" / name)
    return root


def git(root: Path, *args: str) -> None:
    who = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "-C", str(root), *who, *args], check=True, capture_output=True)


def pinned_tag(root: Path) -> str:
    return json.loads((root / "schema" / "VERSION.json").read_text(encoding="utf-8"))["tag"]


def test_the_checked_in_schema_matches_its_pin():
    assert problems(REPO, use_git=False) == []


def test_a_changed_schema_without_a_new_version_fails(tmp_path):
    root = copy(tmp_path)
    spec = json.loads((root / "schema" / "openapi.json").read_text(encoding="utf-8"))
    spec["info"]["title"] += " changed"
    (root / "schema" / "openapi.json").write_text(json.dumps(spec), encoding="utf-8")
    [problem] = problems(root, use_git=False)
    assert "schema/openapi.json changed" in problem
    assert main(["--repo", str(root), "--no-git"]) == 1


@pytest.mark.parametrize(
    "pin",
    [{"tag": "v1", "sha256": "0" * 64}, {"tag": "api-v0", "sha256": "0" * 64}, {"tag": "api-v1"}],
)
def test_a_malformed_pin_fails(tmp_path, pin):
    root = copy(tmp_path)
    (root / "schema" / "VERSION.json").write_text(json.dumps(pin), encoding="utf-8")
    assert problems(root, use_git=False)


def test_a_tag_that_names_another_schema_fails(tmp_path):
    root = copy(tmp_path)
    git(root, "init", "-q")
    git(root, "commit", "-q", "--allow-empty", "-m", "base")
    (root / "schema" / "openapi.json").write_text("{}", encoding="utf-8")
    git(root, "add", "schema")
    git(root, "commit", "-q", "-m", "old schema")
    git(root, "tag", pinned_tag(root))
    shutil.copy(REPO / "schema" / "openapi.json", root / "schema" / "openapi.json")
    [problem] = problems(root)
    assert "already names a different schema" in problem


def test_a_tag_on_the_same_schema_passes(tmp_path):
    root = copy(tmp_path)
    git(root, "init", "-q")
    git(root, "add", "schema")
    git(root, "commit", "-q", "-m", "schema")
    git(root, "tag", pinned_tag(root))
    assert problems(root) == []
