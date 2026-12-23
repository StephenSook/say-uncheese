"""The device-run record check and the APK release check pass good input and refuse bad input."""

import hashlib
import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from check_device_run import problems  # noqa: E402

LIVE = tomllib.loads((ROOT / "deploy/front.toml").read_text())["api_origin"]


def record(**changes):
    good = {
        "platform": "ios",
        "app_id": "app.sayuncheese.ios",
        "version": "1.0",
        "build": "1",
        "device": "iPhone 17 Pro",
        "os": "iOS 26.2",
        "physical": True,
        "distribution": "TestFlight internal",
        "ran_at": "2026-12-20T10:00:00Z",
        "workshop_id": "w-example",
        "api_origin": LIVE,
        "source": "server evidence folder for the workshop",
        "receipt": {
            "status": "complete",
            "N": 2,
            "K": 2,
            "F": 0,
            "pending": 0,
            "unverified": 0,
            "S": 1,
            "U": 2,
            "D": 0,
        },
    }
    good.update(changes)
    return good


def test_good_record_passes():
    assert problems(record()) == []


def test_simulator_and_wrong_origin_fail():
    assert "the iPhone run must be on a physical phone" in problems(record(physical=False))
    assert any("api_origin" in p for p in problems(record(api_origin="https://example.org")))


def test_receipt_must_be_complete_and_add_up():
    bad = record(receipt={**record()["receipt"], "K": 1})
    assert any("do not add up" in p for p in problems(bad))
    unfinished = record(receipt={**record()["receipt"], "status": "incomplete"})
    assert any("status" in p for p in problems(unfinished))
    empty = {**record()["receipt"], "N": 0, "K": 0}
    assert any("proves nothing" in p for p in problems(record(receipt=empty)))


def test_android_may_be_an_emulator_but_needs_its_own_id():
    android = record(platform="android", app_id="app.sayuncheese.android", physical=False)
    assert problems(android) == []
    assert any("app_id" in p for p in problems(record(platform="android")))


def run_apk_check(tmp_path, assets, body, recorded_sum):
    """Run the shell check with a stub gh that serves the given assets."""
    release = tmp_path / "release"
    release.mkdir(parents=True)
    (release / "say-uncheese-0.1.0.apk").write_bytes(body)
    stub = tmp_path / "bin"
    stub.mkdir()
    (stub / "gh").write_text(
        "#!/bin/sh\n"
        'if [ "$2" = view ]; then printf "%s\\n" '
        + " ".join(f'"{a}"' for a in assets)
        + "; exit 0; fi\n"
        'while [ $# -gt 0 ]; do case "$1" in --dir) shift; d=$1;; esac; shift; done\n'
        f'cp "{release}/say-uncheese-0.1.0.apk" "$d/"\n'
    )
    (stub / "gh").chmod(0o755)
    tree = tmp_path / "tree"
    (tree / "scripts").mkdir(parents=True)
    (tree / "evidence/release").mkdir(parents=True)
    script = (ROOT / "scripts/check_release_apk.sh").read_text()
    (tree / "scripts/check_release_apk.sh").write_text(script)
    (tree / "evidence/release/android.json").write_text(
        json.dumps({"tag": TAG, "file": NAME, "sha256": recorded_sum})
    )
    env = {**os.environ, "PATH": f"{stub}:{os.environ['PATH']}"}
    return subprocess.run(
        ["bash", str(tree / "scripts/check_release_apk.sh"), "android-v0.1.0"],
        env=env,
        capture_output=True,
        text=True,
    )


TAG, NAME = "android-v0.1.0", "say-uncheese-0.1.0.apk"
APK = b"PK\x03\x04" + b"apk body" * 16


def test_apk_check_passes_on_the_recorded_file(tmp_path):
    done = run_apk_check(tmp_path, ["say-uncheese-0.1.0.apk"], APK, hashlib.sha256(APK).hexdigest())
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.startswith("OK")


def test_apk_check_fails_without_an_apk_or_on_a_hash_mismatch(tmp_path):
    none = run_apk_check(tmp_path / "a", ["notes.txt"], APK, hashlib.sha256(APK).hexdigest())
    assert none.returncode == 1 and "no .apk asset" in none.stdout
    wrong = run_apk_check(tmp_path / "b", ["say-uncheese-0.1.0.apk"], APK, "0" * 64)
    assert wrong.returncode == 1 and "does not match" in wrong.stdout
    page = b"<html>"
    not_zip = run_apk_check(tmp_path / "c", [NAME], page, hashlib.sha256(page).hexdigest())
    assert not_zip.returncode == 1 and "not a zip" in not_zip.stdout
