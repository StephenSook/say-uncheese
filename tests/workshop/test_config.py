"""The workshop reads only its non-secret settings."""

from dataclasses import FrozenInstanceError

import pytest

from services.workshop.config import Config


@pytest.fixture
def settings(monkeypatch, tmp_path):
    monkeypatch.setenv("SAY_UNCHEESE_ORIGIN_ROOT", str(tmp_path / "origin"))
    monkeypatch.setenv("SAY_UNCHEESE_EVIDENCE_ROOT", str(tmp_path / "evidence"))
    monkeypatch.setenv("SAY_UNCHEESE_PICTURE_HOST", "picture.example.org")
    monkeypatch.delenv("SAY_UNCHEESE_WORKSHOPS_MAX", raising=False)
    monkeypatch.delenv("SAY_UNCHEESE_APPROVAL_TIMEOUT", raising=False)
    return tmp_path


def test_config(settings, monkeypatch):
    config = Config.from_env()
    assert config.origin_root == settings / "origin"
    assert config.evidence_root == settings / "evidence"
    assert config.picture_host == "picture.example.org"
    assert (config.workshops_max, config.approval_timeout) == (1, 120)
    with pytest.raises(FrozenInstanceError):
        config.workshops_max = 2
    monkeypatch.setenv("SAY_UNCHEESE_WORKSHOPS_MAX", "3")
    monkeypatch.setenv("SAY_UNCHEESE_APPROVAL_TIMEOUT", "0.5")
    config = Config.from_env()
    assert (config.workshops_max, config.approval_timeout) == (3, 0.5)


@pytest.mark.parametrize(
    "field,values",
    [
        ("ORIGIN_ROOT", [None, "", " "]),
        ("EVIDENCE_ROOT", [None, ""]),
        ("PICTURE_HOST", [None, "", "bad", "a.local", "x..y", "A.b", "http://a.b", "127.0.0.1"]),
        ("WORKSHOPS_MAX", ["", "0", "-1", "1.5", "abc"]),
        ("APPROVAL_TIMEOUT", ["", "0", "-1", "inf", "nan", "abc"]),
    ],
)
def test_invalid_setting(settings, monkeypatch, field, values):
    name = "SAY_UNCHEESE_" + field
    for value in values:
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
        with pytest.raises(ValueError, match=f"Set {name} to .+"):
            Config.from_env()


def test_file_is_not_a_root(settings, monkeypatch):
    file = settings / "existing"
    file.touch()
    monkeypatch.setenv("SAY_UNCHEESE_EVIDENCE_ROOT", str(file))
    with pytest.raises(ValueError, match="Set SAY_UNCHEESE_EVIDENCE_ROOT to .*directory"):
        Config.from_env()


@pytest.mark.parametrize("field", ["ORIGIN_ROOT", "EVIDENCE_ROOT"])
@pytest.mark.parametrize("protected", ["home", "repo"])
@pytest.mark.parametrize("layout", ["same", "above", "inside", "alias"])
def test_protected_trees_are_off_limits(settings, monkeypatch, field, protected, layout):
    from pathlib import Path

    home = settings / "private" / "home"
    home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    root = home if protected == "home" else Path(__file__).resolve().parents[2]
    alias = settings / "link"
    alias.symlink_to(root, target_is_directory=True)
    value = {"same": root, "above": root.parent, "inside": root / "files", "alias": alias / "files"}
    monkeypatch.setenv("SAY_UNCHEESE_" + field, str(value[layout]))
    with pytest.raises(ValueError, match=field):
        Config.from_env()


def test_idle_seconds(settings, monkeypatch):
    monkeypatch.delenv("SAY_UNCHEESE_IDLE_SECONDS", raising=False)
    assert Config.from_env().idle_seconds == 120
    for seconds in (60, 1800):
        monkeypatch.setenv("SAY_UNCHEESE_IDLE_SECONDS", str(seconds))
        assert Config.from_env().idle_seconds == seconds


@pytest.mark.parametrize("value", ["", "59", "1801", "60.1", "1_20", "bad"])
def test_invalid_idle_seconds(settings, monkeypatch, value):
    monkeypatch.setenv("SAY_UNCHEESE_IDLE_SECONDS", value)
    with pytest.raises(ValueError, match="SAY_UNCHEESE_IDLE_SECONDS"):
        Config.from_env()
