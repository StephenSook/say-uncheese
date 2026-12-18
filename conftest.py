"""Repo-wide pytest rules.

A test marked `live` needs a real gateway, Docker or the network. Under CI it must
fail rather than skip, unless the job declares it provides that environment with
SAY_UNCHEESE_LIVE=1. A silently skipped live test is a false green.
"""

import os

import pytest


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
