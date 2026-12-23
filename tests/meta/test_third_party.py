"""Exercise the inventory on untracked files, as well as a clean checkout."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


def test_unlisted_package_and_media(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "services.toml").write_text(
        '[[service]]\nname="Cloud"\nsource="Vendor"\nlicence="Terms"\ncredit="Compute"\n'
    )
    script = scripts / "check_third_party.py"

    def run(mode, status=0):
        result = subprocess.run(
            [sys.executable, "-B", str(script), mode], cwd=tmp_path, capture_output=True, text=True
        )
        assert result.returncode == status, result.stderr
        return result.stderr

    shutil.copyfile(Path("scripts") / script.name, script)
    run("--write")
    run("--check")
    lock = tmp_path / "web/package-lock.json"
    lock.parent.mkdir()
    pkg = {"node_modules/planted": {"version": "1.2.3", "license": "MIT"}}
    lock.write_text(json.dumps({"packages": pkg}))
    assert "stale" in run("--check", 1)
    run("--write")
    run("--check")
    for name, content in {
        "android/gradle/libs.versions.toml": '[libraries]\nview={module="org:view",version="1"}',
        "ios/Package.resolved": '{"pins":[{"identity":"kit","state":{"version":"1"}}]}',
        "ios/Text.woff2": "sample",
        "art/icon.svg": "sample",
        "requirements-extra.txt": "absent-fixture==1.0",
    }.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        assert "stale" in run("--check", 1)
        # The report is written for reading, but a write with gaps exits 1.
        assert "UNKNOWN" in run("--write", 1)
        assert "UNKNOWN" in run("--check", 1)
    report = (tmp_path / "THIRD-PARTY.md").read_text()
    for name in ("org:view", "kit", "Text.woff2", "icon.svg", "absent-fixture", "planted"):
        assert name in report
    (tmp_path / "ios/OFL.txt").write_text("Fixture licence")
    assert "UNKNOWN" in run("--write", 1)
    assert "ios/OFL.txt" in (tmp_path / "THIRD-PARTY.md").read_text()


@pytest.fixture
def hashed_lock(tmp_path):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "services.toml").write_text(
        '[[service]]\nname="Cloud"\nsource="Vendor"\nlicence="Terms"\ncredit="Compute"\n'
    )
    script = scripts / "check_third_party.py"
    shutil.copyfile(Path("scripts") / script.name, script)
    lock = tmp_path / "requirements-locked.txt"
    digest = "--hash=sha256:" + "0" * 64

    def run():
        return subprocess.run(
            [sys.executable, "-B", str(script), "--write"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
        )

    return lock, digest, run


def test_hashed_requirements(tmp_path, hashed_lock):
    lock, digest, run = hashed_lock
    lock.write_text(
        "# compiled lock\n"
        f"hashed-fixture==2.0 \\\n    {digest} \\\n    {digest}\n"
        "    # via other-fixture\n"
        f"Other_Fixture==3.1 ; python_version >= '3.12' \\\n    {digest}\n"
        f"release==1!2.0rc1.post2+build-3 {digest}\n"
    )

    result = run()
    # The fixtures are not installed, so their licences are UNKNOWN: the rows are written
    # and the write exits 1.
    assert result.returncode == 1 and "UNKNOWN licence" in result.stderr, result.stderr
    report = (tmp_path / "THIRD-PARTY.md").read_text()
    assert "| hashed-fixture | 2.0 |" in report
    assert "| Other_Fixture | 3.1 |" in report
    assert "| release | 1!2.0rc1.post2+build-3 |" in report
    assert "--hash" not in report
    lock.write_text(f"not a pin \\\n    {digest}\n")
    result = run()
    assert result.returncode == 1 and "Expected pinned dependencies" in result.stderr


@pytest.mark.parametrize("prefix", ["", "-r base.txt ", "-c constraints.txt "])
def test_hash_without_pin(hashed_lock, prefix):
    lock, digest, run = hashed_lock
    lock.write_text(f"valid==1.0\n    {prefix}{digest}\n")
    result = run()
    assert result.returncode == 1
    assert "Expected pinned dependencies" in result.stderr and lock.name in result.stderr


@pytest.mark.parametrize("version", ["1..2", "..", "", "1.", "rc1", "1++2", "1/2"])
def test_bad_hashed_version(hashed_lock, version):
    lock, digest, run = hashed_lock
    lock.write_text(f"bad=={version} {digest}\n")
    result = run()
    assert result.returncode == 1
    assert "Expected pinned dependencies" in result.stderr and lock.name in result.stderr


def test_font_licence_kept_elsewhere(tmp_path):
    """Android's res/font holds only fonts, so its licence is named in services.toml."""
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    font = "android/res/font/face.ttf"
    licence = "android/assets/licenses/OFL.txt"
    (scripts / "services.toml").write_text(
        '[[service]]\nname="Cloud"\nsource="Vendor"\nlicence="Terms"\ncredit="Compute"\n'
        f'[licences]\n"{font}" = "{licence}"\n'
    )
    script = scripts / "check_third_party.py"
    shutil.copyfile(Path("scripts") / script.name, script)

    def run(mode):
        return subprocess.run(
            [sys.executable, "-B", str(script), mode], cwd=tmp_path, capture_output=True, text=True
        )

    (tmp_path / font).parent.mkdir(parents=True)
    (tmp_path / font).write_text("sample")
    missing = run("--write")
    assert missing.returncode == 1 and "missing licence file" in missing.stderr
    (tmp_path / licence).parent.mkdir(parents=True)
    (tmp_path / licence).write_text("Fixture licence")
    assert run("--write").returncode == 0
    assert run("--check").returncode == 0, run("--check").stderr
    row = next(
        line
        for line in (tmp_path / "THIRD-PARTY.md").read_text().splitlines()
        if "face.ttf" in line
    )
    assert licence in row
