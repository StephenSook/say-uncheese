"""Building the oracle inside a non-live test never reaches the network."""

import importlib.util
from pathlib import Path

HERE = Path(__file__).parent


def fixture_module():
    spec = importlib.util.spec_from_file_location("guard_diff_fixture", HERE / "conftest.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_oracle_builds_offline_even_on_ci(monkeypatch):
    module = fixture_module()
    calls = []
    monkeypatch.setattr(module.subprocess, "run", lambda args, **kwargs: calls.append(list(args)))
    monkeypatch.delenv("GUARD_ORACLE_BIN", raising=False)
    monkeypatch.setenv("CI", "true")
    monkeypatch.setenv("GITHUB_RUN_ID", "1")
    module.oracle_binary()
    builds = [call for call in calls if call[:2] == ["cargo", "build"]]
    assert len(builds) == 1
    assert "--offline" in builds[0]
    assert not [call for call in calls if "fetch" in call]
