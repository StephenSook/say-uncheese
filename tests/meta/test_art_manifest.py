import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

SCRIPT = Path("scripts/art_manifest.py").resolve()


def test_checkout_manifest_gate():
    command = "python -B -I scripts/art_manifest.py --check"
    jobs = yaml.safe_load(Path(".github/workflows/ci.yml").read_text())["jobs"]
    steps = jobs["public-checklist"]["steps"]
    assert [line for step in steps for line in step.get("run", "").splitlines()].count(command) == 1
    local = subprocess.check_output(["make", "-n", "ci-local"], text=True)
    assert local.splitlines().count(command) == 1


def check(root, *paths, error=None):
    run = subprocess.run(
        [sys.executable, "-I", SCRIPT, "--check", *paths],
        cwd=root,
        capture_output=True,
        text=True,
    )
    assert run.returncode == int(error is not None), run.stderr
    if error:
        assert error in run.stderr
    return run.stdout


@pytest.fixture
def art(tmp_path):
    file = tmp_path / "art/sub/picture.png"
    file.parent.mkdir(parents=True)
    file.write_bytes(b"picture")
    row = {
        "path": "art/sub/picture.png",
        "sha256": hashlib.sha256(file.read_bytes()).hexdigest(),
        "prompt_sha256": hashlib.sha256(b"prompt").hexdigest(),
        "date": "2026-12-01",
        "model": "fixture",
        "licence": "fixture",
        "credits": 0.5,
    }
    return file, tmp_path / "art/MANIFEST.json", row


def test_absent(tmp_path):
    assert "0 files" in check(tmp_path)


def test_inventory(tmp_path, art):
    file, manifest, row = art
    check(tmp_path, error="no row")
    manifest.write_text(json.dumps([row]))
    assert "1 file" in check(tmp_path)
    (tmp_path / "art/new.svg").touch()
    check(tmp_path, error="no row")
    check(tmp_path, row["path"])
    check(tmp_path, "art/sub")
    file.write_bytes(b"changed")
    check(tmp_path, "art/sub", error="hash")
    file.unlink()
    check(tmp_path, error="no file")


@pytest.mark.parametrize(
    "field", ["path", "sha256", "prompt_sha256", "date", "model", "licence", "credits"]
)
def test_required(tmp_path, art, field):
    _, manifest, row = art
    del row[field]
    manifest.write_text(json.dumps([row]))
    check(tmp_path, error=field)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("credits", True),
        ("credits", "1"),
        ("date", "2026-02-29"),
        ("prompt_sha256", "unknown"),
        ("licence", " "),
        ("model", None),
    ],
)
def test_bad_value(tmp_path, art, field, value):
    _, manifest, row = art
    row[field] = value
    manifest.write_text(json.dumps([row]))
    check(tmp_path, error=field)


def test_duplicate(tmp_path, art):
    _, manifest, row = art
    manifest.write_text(json.dumps([row, row]))
    check(tmp_path, error="duplicate")


def test_web_art_needs_a_row(tmp_path, art):
    file, manifest, row = art
    manifest.write_text(json.dumps([row]))
    web = tmp_path / "web/public/art"
    web.mkdir(parents=True)
    (web / "README.md").write_text("notes are not art")
    assert "1 files checked in art/ and web/public/art/" in check(tmp_path)
    (web / "helper.png").write_bytes(b"helper")
    check(tmp_path, error="web/public/art/helper.png: no row")
