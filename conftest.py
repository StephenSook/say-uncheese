"""Repo-wide pytest rules.

A test marked `live` needs a real gateway, Docker or the network. Under CI it must
fail rather than skip, unless the job declares it provides that environment with
SAY_UNCHEESE_LIVE=1. A silently skipped live test is a false green.
"""

import json
import os
from pathlib import Path

import pytest


def pytest_addoption(parser):
    # Registered here so `pytest --live` works whatever paths are selected.
    parser.addoption("--live", action="store_true", help="Run the OpenShell live tests")


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    # Count after -m and -k. Nested pytest processes must run their own full suite.
    value = os.environ.pop("SAY_UNCHEESE_TEST_SHARD", None)
    if value is None:
        return
    from scripts.pytest_shards import assign, parse_shard

    try:
        index, count = parse_shard(value)
    except ValueError as error:
        raise pytest.UsageError(str(error)) from error

    table = Path(__file__).parent / "scripts/pytest_seconds.json"
    seconds = json.loads(table.read_text()) if table.exists() else {}
    paths = [item.nodeid.partition("::")[0] for item in items]
    owners = assign(paths, seconds, count)
    selected, other = [], []
    for item, path in zip(items, paths, strict=True):
        (selected if owners[path] == index else other).append(item)
    report = config.rootpath / f"test-results/python-shard-{index}.txt"
    report.parent.mkdir(exist_ok=True)
    report.write_text(f"selected={len(selected)} total={len(items)} shard={value}\n")
    config.hook.pytest_deselected(items=other)
    items[:] = selected


def pytest_runtest_setup(item):
    if not item.get_closest_marker("live"):
        return
    in_ci = os.environ.get("CI") == "true"
    live_env = os.environ.get("SAY_UNCHEESE_LIVE") == "1"
    if in_ci and not live_env:
        pytest.fail(
            "live test collected in a CI job without SAY_UNCHEESE_LIVE=1: "
            "run it in the e2e job, or deselect it with -m 'not live'",
            pytrace=False,
        )
