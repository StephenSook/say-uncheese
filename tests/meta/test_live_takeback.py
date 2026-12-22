"""Keep the whole visit off the merge path and off hosted models."""

import re
import shlex
from pathlib import Path

import yaml


def test_live_takeback_workflow():
    text = Path(".github/workflows/live-takeback.yml").read_text()
    workflow = yaml.load(text, Loader=yaml.BaseLoader)  # Keep "on" as a string.
    assert set(workflow["on"]) == {"workflow_dispatch", "schedule"}
    (nightly,) = workflow["on"]["schedule"]
    minute, hour, *days = nightly["cron"].split()
    assert 0 <= int(minute) < 60 and 0 <= int(hour) < 24 and days == ["*", "*", "*"]
    (job,) = workflow["jobs"].values()
    steps = job["steps"]
    assert "if" not in job and "strategy" not in job
    assert not re.search(r"(?i)\bsecrets\b|github\.token|\b\w*_(?:key|token|secret)\b", text)
    assert not workflow.get("env") and not job.get("env")
    (visit,) = [step for step in steps if "pytest" in step.get("run", "")]
    assert "if" not in visit and "continue-on-error" not in visit
    assert all(not step.get("env") for step in steps if step is not visit)
    assert visit["env"] == {
        "SAY_UNCHEESE_LIVE": "1",
        "SAY_UNCHEESE_HELPER_COUNT": "1",
        "SAY_UNCHEESE_MODEL_ROUTE": "ollama",
        "SAY_UNCHEESE_LOCAL_MODEL": "granite4:micro",
        "SAY_UNCHEESE_PICTURE_HOST": "${{ steps.picture.outputs.host }}",
    }
    assert "ollama pull granite4:micro" in text
    assert shlex.split(visit["run"]) == [
        ".venv/bin/python",
        "-B",
        "-m",
        "pytest",
        "-q",
        "-m",
        "live",
        "tests/live/test_live_workshop.py",
    ]
    (upload,) = [s for s in steps if s.get("uses", "").startswith("actions/upload-artifact@")]
    assert steps.index(upload) > steps.index(visit) and upload["if"] == "always()"
    assert upload["with"]["path"] == "evidence/openshell-live/*/test_live_workshop.json"
    assert upload["with"]["if-no-files-found"] == "error"
