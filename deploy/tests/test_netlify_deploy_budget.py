"""Only successful production deploys created in the UTC month count."""

import json
import subprocess
import sys

import pytest


def deploy(created="2026-12-01T00:00:00Z", context="production", state="ready"):
    return {"created_at": created, "context": context, "state": state}


def budget(rows):
    return subprocess.run(
        [
            sys.executable,
            "-B",
            "-I",
            "scripts/netlify_deploy_budget.py",
            "--cap",
            "12",
            "--month",
            "2026-12",
        ],
        input=json.dumps(rows),
        text=True,
        capture_output=True,
    )


@pytest.mark.parametrize("count", [0, 11, 12, 13])
def test_limit(count):
    result = budget([deploy()] * count)
    assert result.stdout.strip() == str(count)
    assert result.returncode == int(count >= 12)


def test_month_and_status():
    result = budget(
        [
            deploy("2026-11-30T23:59:59Z"),
            deploy("2026-12-01T00:00:00+01:00"),
            deploy("2026-11-30T23:30:00-01:00"),
            deploy(),
            deploy("2026-12-31T23:59:59.999Z"),
            deploy("2027-01-01T00:00:00Z"),
            deploy(context="deploy-preview"),
            deploy(context="branch-deploy"),
            deploy(state="error"),
            deploy(state="building"),
        ]
    )
    assert result.returncode == 0
    assert result.stdout.strip() == "3"


@pytest.mark.parametrize("bad", [{}, [{}], [deploy("2026-12-01")], [deploy("bad")]])
def test_fail_closed(bad):
    result = budget(bad)
    assert result.returncode != 0 and "invalid" in result.stderr.lower()
