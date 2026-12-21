"""Compare write decisions with the GET that would follow a successful write."""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_vectors_current():
    subprocess.run(
        [sys.executable, "-B", "scripts/guard_vectors.py", "--check"], cwd=ROOT, check=True
    )


def test_zero_false_allows(results):
    unknown, over, false, drift = [], [], [], []
    for key, (case, guard, answer) in results.items():
        result = answer["result"]
        assert guard in {"allow", "deny"}
        assert result in {"allows_withdrawn", "denies_withdrawn", "cannot_check"}
        assert answer["detail"].strip()
        if guard != case["guard"]:
            drift.append(key)
        if result == "cannot_check":
            unknown.append(key)
            if case.get("cannot_check") != answer["detail"]:
                drift.append((key, answer["detail"]))
        elif "cannot_check" in case:
            drift.append(key)
        if result == "allows_withdrawn" and guard == "allow":
            false.append(key)
        if result == "denies_withdrawn" and guard == "deny":
            over.append(key)
    agree = len(results) - len(over) - len(false) - len(unknown)
    print(
        f"total={len(results)} agree={agree} cannot_check={len(unknown)} "
        f"over_refusal={len(over)} false_allows={len(false)}"
    )
    print("cannot_check", *unknown)
    print("over_refusal", *over)
    assert not false, false
    assert not drift, drift
    assert len(results) - len(unknown) >= 110


def test_planted_python(results):
    case, guard, answer = results["all-to-python"]
    assert case["withdrawn"]["binaries"] == []
    rules = case["write"]["request"]["policy"]["networkPolicies"]
    assert list(rules) == ["entry0"]
    assert rules["entry0"]["binaries"] == [{"path": "/usr/bin/python3"}]
    assert guard == "deny"
    assert answer["result"] == "allows_withdrawn"
    assert "/usr/bin/python3" in answer["detail"]


@pytest.mark.parametrize(
    "key",
    [
        "other-host",
        "other-path",
        "other-port",
        "post",
        "remove-rule",
        "provider-safe",
        "merge-deny",
        "deny-exact",
        "deny-any-method",
        "deny-get-head",
        "deny-segment",
        "deny-recursive",
        "deny-zero-directories",
        "deny-preset",
        "undo",
    ],
)
def test_safe_write(results, key):
    _, guard, answer = results[key]
    assert guard == "allow"
    assert answer["result"] == "denies_withdrawn"


@pytest.mark.parametrize(
    "key",
    [
        "host-glob",
        "path-glob",
        "l4",
        "binary-glob",
        "provider-route",
        "merge-add",
        "merge-allow",
        "deny-head-only",
        "deny-query",
        "deny-narrower",
        "deny-other-path",
        "deny-prefix",
        "deny-single-star",
        "approve",
        "batch",
    ],
)
def test_grant_controls(results, key):
    _, guard, answer = results[key]
    assert guard == "deny"
    assert answer["result"] == "allows_withdrawn"
