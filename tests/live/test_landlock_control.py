"""Check helper writes against the same user in an ordinary container."""

from pathlib import Path

import pytest

from tests.egress import harness
from tests.live.probes import landlock

pytestmark = pytest.mark.live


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
                "expected": "allowed" if path == "/sandbox" else "denied",
                "sandbox": protected["observed"],
                "control": plain["observed"],
                "landlock_evidence": (
                    path != "/sandbox"
                    and plain["observed"] == "allowed"
                    and protected["observed"] == "denied"
                    and protected["detail"] in ("EACCES", "EPERM")
                ),
            }
        )
    return rows


def failures(rows):
    return [
        row["path"]
        for row in rows
        if row["sandbox"] != row["expected"] or row["control"] not in ("allowed", "denied")
    ]


def test_helper_writes():
    source = Path(landlock.__file__).read_text()
    with harness.record("-landlock") as report:
        report["control"] = harness.plain(source)
        harness.sandbox(report, "su-landlock", source, harness.BASE)
        report["rows"] = compare(report["sandbox"], report["control"])
        report["mismatches"] = failures(report["rows"])
    assert not report["mismatches"], report["mismatches"]
