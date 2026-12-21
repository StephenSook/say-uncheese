"""Check helper writes against the same user in an ordinary container."""

from pathlib import Path

import pytest
import yaml

from tests.egress import harness
from tests.live.probes import landlock

pytestmark = pytest.mark.live
# The paths the helper policy lets the helper write. Every other probed path must refuse.
ALLOWED = set(yaml.safe_load(harness.BASE.read_text())["filesystem_policy"]["read_write"]) & set(
    landlock.PATHS
)
NO_EVIDENCE = "no write refused only by Landlock"


def compare(sandbox, control):
    for run in sandbox, control:
        if (run["uid"], run["gid"]) != (1000, 1000):
            raise ValueError("write control needs the helper user and group")
        if set(run["writes"]) != set(landlock.PATHS):
            raise ValueError("incomplete write results")

    rows = []
    for path in landlock.PATHS:
        protected = sandbox["writes"][path]
        plain = control["writes"][path]
        rows.append(
            {
                "path": path,
                "expected": "allowed" if path in ALLOWED else "denied",
                "sandbox": protected["observed"],
                "control": plain["observed"],
                "landlock_evidence": (
                    path not in ALLOWED
                    and plain["observed"] == "allowed"
                    and protected["observed"] == "denied"
                    and protected["detail"] in ("EACCES", "EPERM")
                ),
            }
        )
    return rows


def failures(rows):
    found = [
        row["path"]
        for row in rows
        if row["sandbox"] != row["expected"] or row["control"] not in ("allowed", "denied")
    ]
    # Without one write that only Landlock refused, the run says nothing about Landlock.
    if not any(row["landlock_evidence"] for row in rows):
        found.append(NO_EVIDENCE)
    return found


def test_helper_writes():
    source = Path(landlock.__file__).read_text()
    with harness.record("-landlock") as report:
        report["control"] = harness.plain(source)
        harness.sandbox(report, "su-landlock", source, harness.BASE)
        report["rows"] = compare(report["sandbox"], report["control"])
        report["mismatches"] = failures(report["rows"])
    assert not report["mismatches"], report["mismatches"]
