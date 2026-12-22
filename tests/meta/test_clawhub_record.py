"""C25: the ClawHub listing record matches the plugin package in this repo."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "openclaw/plugin/package.json"
RECORDS = ROOT / "evidence/clawhub"


def record_for(version):
    path = RECORDS / f"say-uncheese-{version}.json"
    assert path.is_file(), f"no ClawHub record for version {version}: {path}"
    return json.loads(path.read_text())


def test_record_matches_package():
    package = json.loads(PACKAGE.read_text())
    record = record_for(package["version"])
    assert record["name"] == package["name"]
    assert record["version"] == package["version"]
    assert record["family"] == "code-plugin"
    assert record["source_repo"] == "StephenSook/say-uncheese"
    assert record["source_path"] == "openclaw/plugin"
    assert re.fullmatch(r"[0-9a-f]{40}", record["source_commit"])
    assert record["source"] == (
        f"github:{record['source_repo']}@{record['source_commit']}:{record['source_path']}"
    )


def test_record_says_published_and_clean():
    record = record_for(json.loads(PACKAGE.read_text())["version"])
    assert record["publication_state"] == "published"
    assert record["scan_status"] == "clean"
    assert record["owner_handle"] == "stephensook"
    assert re.fullmatch(r"[0-9a-f]{64}", record["artifact_sha256"])
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}Z", record["checked_at"])
