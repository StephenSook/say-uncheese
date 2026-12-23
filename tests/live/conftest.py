"""Require a local opt-in before pytest sets up a live gateway fixture."""

import os

import pytest


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    # Leave CI to the repo-wide rule. The live jobs already set SAY_UNCHEESE_LIVE.
    if os.environ.get("CI") == "true" or os.environ.get("SAY_UNCHEESE_LIVE") == "1":
        return
    if item.get_closest_marker("live") and not item.config.getoption("--live"):
        pytest.skip("Pass --live on a configured gateway host.")
