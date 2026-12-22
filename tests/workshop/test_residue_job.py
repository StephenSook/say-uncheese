"""Rehearse the VM job with local rooms and explicit layer paths."""

import json
import shutil
from contextlib import closing
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tests.renderer.fixtures import snowman
from tests.workshop.doubles import RecordingEnvironment


def test_wrapper_checks_release_before_disruption():
    script = Path("deploy/run_residue.sh").read_text()
    assert script.index("$(fingerprint remote)") < script.index("systemctl stop")
    assert "flock -n /run/say-uncheese.lock" in script
    assert "trap cleanup EXIT" in script and "systemctl start" in script
    assert "umask 077" in script and "evidence/residue/" in script
    assert "--tunnel-through-iap" in script and "report.json" in script


def test_docker_roots_require_each_role_and_real_layer(tmp_path, monkeypatch):
    from eval import run_residue as job

    layers = [tmp_path / "one", tmp_path / "two"]
    ids = ["a" * 64, "b" * 64]
    rows = []
    for role, path in zip(("sandbox", "supervisor"), layers, strict=True):
        path.mkdir()
        rows.append(["box", role, str(path)])

    def inspect(*args, **kwargs):
        return "".join(json.dumps(row) + "\n" for row in rows)

    monkeypatch.setattr(job.subprocess, "check_output", inspect)
    info = {"boxes": ["box"], "ids": ids}
    assert set(job.layers(info).values()) == set(layers)
    rows[1][2] = ""
    with pytest.raises(ValueError):
        job.layers(info)
    rows.pop()
    with pytest.raises(ValueError):
        job.layers(info)


def test_scan_requires_live_roots_and_finds_leftovers(tmp_path):
    from eval import run_residue as job

    picture = snowman()
    room = tmp_path / "room"
    room.mkdir()
    (room / "ledger").write_bytes(b"clean")
    old = tmp_path / "old"
    roots = {"A/state": old, "B/room": room}
    result = job.search(picture, roots, removed={"A/state"})
    assert result["clean"] and result["roots"]["A/state"]["missing"]
    assert not job.search(picture, roots, removed=set())["clean"]
    old.mkdir()
    (old / "copy").write_bytes(b"x" + picture[:4096])
    dirty = job.search(picture, roots, removed={"A/state"})
    assert not dirty["clean"]
    assert dirty["roots"]["A/state"]["blocks"] == [("copy", 1, 0)]
    assert not job.search(picture, {}, removed=set())["clean"]


def test_room_inventory_checks_profiles(tmp_path):
    from eval import run_residue as job

    state = tmp_path / "state"
    profile = state / "home/.openclaw-one"
    profile.mkdir(parents=True)
    (profile / "openclaw.json").write_text("{}")
    gateway = SimpleNamespace(state=state, sandboxes=["box"], leftover_containers=Mock())
    env = SimpleNamespace(
        root=tmp_path, gateway=gateway, profiles={"one": SimpleNamespace(dir=profile)}
    )
    roots = job.inventory(env, ["one"])
    assert set(roots.values()) == {tmp_path, state, profile}
    with pytest.raises(ValueError):
        job.inventory(env, ["one", "two"])
    profile.rename(tmp_path / "elsewhere")
    profile.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(ValueError):
        job.inventory(env, ["one"])


@pytest.mark.parametrize("leak", [False, True])
def test_two_room_job(tmp_path, monkeypatch, capsys, leak):
    from eval import run_residue as job
    from services.workshop.config import Config
    from services.workshop.service import Workshops

    drawing = snowman()
    envs = []

    def factory(wid, path):
        assert len(envs) < 2
        env = RecordingEnvironment(["helper-1"], b"card", {}, [])
        state = tmp_path / f"state-{len(envs)}"
        profile = state / "home/.openclaw-one"
        profile.mkdir(parents=True)
        (profile / "openclaw.json").write_text("{}")
        if envs:
            assert envs[0].stopped.is_set()
            if leak:
                (profile / "fragment").write_bytes(b"x" + drawing[:4096])
        envs.append(env)
        env.root = path.parent
        env.profiles = {"helper-1": SimpleNamespace(dir=profile)}
        env.gateway = SimpleNamespace(state=state, sandboxes=["box"], leftover_containers=list)
        env.render_plain = lambda template: b"plain"
        env.healthy = lambda: True
        env.adopt = lambda name: setattr(env, "wid", name)

        def teardown():
            shutil.rmtree(state)
            env.stopped.set()

        env.teardown = teardown
        return env.factory(wid, path)

    monkeypatch.setattr(job.sys, "stdin", StringIO("continue\ncontinue\n"))
    config = Config(tmp_path / "origin", "picture.example.org", tmp_path / "rooms", ready_room=True)
    with closing(Workshops(config, factory, helper_count=1)) as rooms:
        result = job.visits(rooms, drawing)
        assert result["clean"] is not leak
        assert result["cards"] == 2 and result["control"]["whole"] == 1
        assert result["roots"]["A/state"]["missing"]
        assert result["roots"]["A/room"]["files"] > 0
        assert result["roots"]["B/state"]["block_count"] == int(leak)
        assert not list(envs[1].root.glob("tmp*"))
    assert len(capsys.readouterr().out.splitlines()) == 2


@pytest.mark.parametrize("case", ["clean", "no-control", "partial-control", "layer-hit"])
def test_parent_scans_while_worker_holds_b(tmp_path, monkeypatch, case):
    from eval import run_residue as job

    monkeypatch.chdir(tmp_path)
    Path("RELEASE").write_text("a" * 40)
    count = (len(snowman()) + 4095) // 4096
    control = {"whole": int(case != "no-control"), "blocks": count - int(case == "partial-control")}
    host = json.dumps({"clean": True, "control": control})
    layer = tmp_path / "B"
    layer.mkdir()
    if case == "layer-hit":
        (layer / "copy").write_bytes(snowman())
    monkeypatch.setattr(job, "layers", lambda name: {"layer": tmp_path / name})
    script = """
import json, sys
for name in ("A", "B"):
    print(json.dumps(name), flush=True)
    assert input() == "continue"
print(sys.argv[1])
"""
    report = job.supervise([job.sys.executable, "-I", "-B", "-c", script, host])
    assert report["passed"] is (case == "clean")
    assert report["docker"]["roots"]["B/layer"]["whole_count"] == int(case == "layer-hit")
