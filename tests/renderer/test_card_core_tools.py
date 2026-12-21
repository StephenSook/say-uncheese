"""The card tools stay offline in tests and never rewrite pinned vectors unasked."""

import importlib.util
import sys
from pathlib import Path

import pytest

from tests.renderer import test_card_core_parity as parity

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/card_vectors.py"


def test_the_card_build_is_offline_under_ci(monkeypatch):
    """The Python job fetches every locked crate before its tests, so no test fetches."""
    calls = []
    monkeypatch.setattr(parity.subprocess, "run", lambda cmd, **_: calls.append(list(cmd)))
    monkeypatch.setenv("CI", "true")
    assert parity.build_card() == parity.CRATE / "target/release/card"
    assert calls == [["cargo", "build", "--locked", "--offline", "--release", "--bin", "card"]]


def test_vectors_are_written_only_on_request(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("card_vectors", SCRIPT)
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    target = tmp_path / "cases.json"
    monkeypatch.setattr(tool, "VECTORS", target)
    monkeypatch.setattr(tool, "generate", lambda: [])
    monkeypatch.setattr(sys, "argv", ["card_vectors.py"])
    with pytest.raises(SystemExit) as stop:
        tool.main()
    assert stop.value.code == 2 and not target.exists()
    monkeypatch.setattr(sys, "argv", ["card_vectors.py", "--write"])
    tool.main()
    assert target.read_text() == "[]\n"
