"""The helper profile holds the isolation the product depends on (no OpenClaw needed)."""

from __future__ import annotations

import copy
import json
import os
import signal
import sqlite3
import stat
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock

import pytest

from services.broker import openclaw_profile as op

VALUES = {
    "MODEL_ID": "ollama/granite4:small-h",
    "OPENSHELL_WRAPPER": "/tmp/su.x/home/openshell-wrap.sh",
    "GATEWAY_NAME": "su-test",
    "SANDBOX_IMAGE": "say-uncheese-sandbox:dev",
    "BASE_POLICY": "/tmp/su.x/home/policies/helper.base.yaml",
}


def test_rendered_profile_passes_the_isolation_check(tmp_path):
    cfg = json.loads((make_profile(tmp_path).build() / "openclaw.json").read_text())
    op.check(cfg)
    shell = cfg["plugins"]["entries"]["openshell"]["config"]
    assert shell["gateway"] == "su-test" and shell["from"] == "say-uncheese-sandbox:dev"
    assert "${" not in json.dumps(cfg)
    # Only our two workspace skills reach the prompt (measured: 30 bundled skills drowned them).
    assert cfg["skills"]["allowBundled"] == []
    # Plugin skills load with their plugin (measured: browser-automation and canvas stayed).
    for plugin in ("browser", "canvas", "github"):
        assert cfg["plugins"]["entries"][plugin] == {"enabled": False}


def test_a_helper_command_runs_to_its_end():
    """OpenClaw answers "Command still running" after 10 seconds when the process tool is on.

    Asking for access takes about that long, and a card download takes longer. On 2026-12-20 a
    helper lost its approval that way and asked again. With the tool off, exec waits for the end.
    """
    tools = op.render(VALUES)["tools"]
    assert tools["sandbox"]["tools"]["allow"] == ["exec", "read", "write", "ls"]
    assert "process" in tools["deny"]


def test_value_cannot_inject_configuration():
    hostile = dict(VALUES, GATEWAY_NAME='x", "autoProviders": true, "y": "')
    cfg = op.render(hostile)
    assert cfg["plugins"]["entries"]["openshell"]["config"]["autoProviders"] is False
    assert cfg["plugins"]["entries"]["openshell"]["config"]["gateway"] == hostile["GATEWAY_NAME"]


@pytest.mark.parametrize("drop", list(op.PLACEHOLDERS))
def test_every_placeholder_is_required(drop):
    with pytest.raises(op.ProfileError, match="missing template values"):
        op.render({k: v for k, v in VALUES.items() if k != drop})


def test_unknown_and_empty_values_refused():
    with pytest.raises(op.ProfileError, match="unknown template values"):
        op.render(dict(VALUES, EXTRA="x"))
    with pytest.raises(op.ProfileError, match="nonempty string"):
        op.render(dict(VALUES, SANDBOX_IMAGE=""))


@pytest.mark.parametrize(
    "mutate,message",
    [
        (lambda c: c["agents"]["defaults"]["sandbox"].update(mode="non-main"), "sandboxed"),
        (lambda c: c["agents"]["defaults"]["sandbox"].update(backend="docker"), "sandboxed"),
        (lambda c: c["agents"]["defaults"]["sandbox"].update(scope="shared"), "sandboxed"),
        (lambda c: c["tools"]["sandbox"]["tools"]["allow"].append("edit"), "exactly"),
        (lambda c: c["tools"]["sandbox"]["tools"]["allow"].append("process"), "exactly"),
        (lambda c: c["tools"]["deny"].remove("process"), "process"),
        (lambda c: c["tools"]["deny"].remove("group:web"), "group:web"),
        (lambda c: c["tools"]["deny"].remove("group:plugins"), "group:plugins"),
        (lambda c: c["tools"]["deny"].remove("secrets"), "secrets"),
        (lambda c: c["tools"]["elevated"].update(enabled=True), "elevated"),
        (lambda c: c["tools"].pop("elevated"), "elevated"),
        (lambda c: c["tools"].update(toolSearch=True), "toolSearch"),
        (lambda c: c["tools"].pop("toolSearch"), "toolSearch"),
        (lambda c: c["tools"].update(toolSearch={"mode": "directory"}), "toolSearch"),
        (lambda c: c["plugins"]["entries"]["openshell"]["config"].update(autoProviders=True),
         "autoProviders"),
        (lambda c: c.pop("skills"), "bundled skills"),
        (lambda c: c["skills"].pop("allowBundled"), "bundled skills"),
        (lambda c: c["skills"].update(allowBundled=["github"]), "bundled skills"),
        (lambda c: c["plugins"]["entries"]["browser"].update(enabled=True), "plugin browser"),
        (lambda c: c["plugins"]["entries"].pop("canvas"), "plugin canvas"),
        (lambda c: c["plugins"]["entries"].pop("github"), "plugin github"),
    ],
)  # fmt: skip
def test_check_refuses_each_weakening(mutate, message):
    cfg = copy.deepcopy(op.render(VALUES))
    mutate(cfg)
    with pytest.raises(op.ProfileError, match=message):
        op.check(cfg)


class FakeGateway:
    name = "su-test"

    def __init__(self, home: Path, cli: Path):
        self.home, self.cli = home, cli

    def env(self):
        return {
            "HOME": str(self.home),
            "OPENSHELL_LOCAL_TLS_DIR": str(self.home / ".local/state/openshell/tls"),
        }


def make_profile(tmp_path: Path, **kw) -> op.HelperProfile:
    home = tmp_path / "home with space"
    home.mkdir()
    ext = tmp_path / "extensions"
    (ext / "openshell").mkdir(parents=True)
    (ext / "openshell" / "package.json").write_text("{}")
    fake_bin = tmp_path / "openclaw"
    fake_bin.write_text("#!/bin/sh\n")
    policy = tmp_path / "helper.base.yaml"
    policy.write_text("version: 1\n")
    return op.HelperProfile(
        gateway=FakeGateway(home, tmp_path / "bin" / "openshell"),
        model=op.ollama_route(),
        image="say-uncheese-sandbox:dev",
        base_policy=policy,
        extensions=ext,
        openclaw=fake_bin,
        **kw,
    )


def test_build_installs_plugin_files_outside_workspace(tmp_path):
    pdir = make_profile(tmp_path).build()
    cfg = json.loads((pdir / "openclaw.json").read_text())
    plugin = pdir / "extensions/say-uncheese"
    source = op.REPO / "openclaw/plugin"
    files = {
        "package.json",
        "openclaw.plugin.json",
        "index.js",
        "files.js",
        "hooks.js",
        "command.js",
    }
    assert {p.name for p in plugin.iterdir()} == files
    for name in files:
        assert (plugin / name).read_bytes() == (source / name).read_bytes()
    entry = cfg["plugins"]["entries"]["say-uncheese"]
    assert entry["enabled"] is True
    salt = entry["config"]["session_salt"]
    assert len(bytes.fromhex(salt)) == 32
    assert "channels" not in cfg and "bindings" not in cfg
    assert entry["config"] == {
        "session_salt": salt,
        "state_file": str(pdir / "withdrawn.json"),
        "record_file": str(pdir / "tool-calls.jsonl"),
        "session_file": str(pdir / "session.json"),
    }
    state = Path(entry["config"]["state_file"])
    assert json.loads(state.read_bytes()) == {"revision": 0, "withdrawn": []}
    assert stat.S_IMODE(state.stat().st_mode) == 0o600
    assert not Path(entry["config"]["session_file"]).exists()
    (plugin / "index.js").unlink()
    with pytest.raises(op.ProfileError, match="say-uncheese"):
        op.check(cfg)


@pytest.mark.parametrize("change", ["missing", "disabled", "denied", "global", "load"])
def test_check_requires_takeback_plugin(tmp_path, change):
    pdir = make_profile(tmp_path).build()
    cfg = json.loads((pdir / "openclaw.json").read_text())
    plugins = cfg["plugins"]
    entries = plugins["entries"]
    if change == "missing":
        entries.pop("say-uncheese", None)
    elif change == "disabled":
        entries["say-uncheese"] = {"enabled": False}
    elif change == "denied":
        plugins["deny"] = ["say-uncheese"]
    elif change == "global":
        plugins["enabled"] = False
    else:
        plugins["load"] = {"paths": [str(pdir / "workspace")]}
    with pytest.raises(op.ProfileError, match="say-uncheese"):
        op.check(cfg)


@pytest.mark.parametrize("key", ["state_file", "record_file", "session_file"])
def test_check_pins_takeback_plugin_paths(tmp_path, key):
    pdir = make_profile(tmp_path).build()
    cfg = json.loads((pdir / "openclaw.json").read_text())
    cfg["plugins"]["entries"]["say-uncheese"]["config"][key] = str(pdir / "workspace" / key)
    with pytest.raises(op.ProfileError, match="say-uncheese"):
        op.check(cfg)


@pytest.mark.parametrize("name", ["withdrawn.json", "record", "session", "index.js"])
def test_takeback_plugin_refuses_links_into_the_workspace(tmp_path, name):
    profile = make_profile(tmp_path)
    pdir = profile.build()
    cfg = json.loads((pdir / "openclaw.json").read_text())
    if name == "index.js":
        path = pdir / "extensions/say-uncheese/index.js"
    elif name == "withdrawn.json":
        path = pdir / name
    else:
        path = Path(cfg["plugins"]["entries"]["say-uncheese"]["config"][name + "_file"])
    target = pdir / "workspace" / name
    if path.exists():
        path.rename(target)
    path.symlink_to(target)
    with pytest.raises(op.ProfileError, match="say-uncheese"):
        op.check(cfg)
    if name == "withdrawn.json":
        with pytest.raises(op.ProfileError):
            profile.withdraw(1, [])


def test_withdraw_replaces_the_state_and_refuses_older_revisions(tmp_path):
    profile = make_profile(tmp_path)
    with pytest.raises(op.ProfileError, match="build"):
        profile.withdraw(1, [])
    path = profile.build() / "withdrawn.json"
    paths = ["/p/retired", "retired"]
    with path.open() as old:
        profile.withdraw(4, paths)
        assert json.load(old) == {"revision": 0, "withdrawn": []}
        assert os.fstat(old.fileno()).st_ino != path.stat().st_ino
    profile.withdraw(4, paths)
    with pytest.raises(op.ProfileError, match="revision"):
        profile.withdraw(3, [])
    assert json.loads(path.read_bytes()) == {"revision": 4, "withdrawn": paths}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_withdraw_preserves_state_on_failed_replace(tmp_path, monkeypatch):
    profile = make_profile(tmp_path)
    path = profile.build() / "withdrawn.json"
    original = path.read_bytes()

    def fail(source, target):
        assert Path(target) == path
        assert Path(source).parent == path.parent
        assert json.loads(Path(source).read_bytes()) == {"revision": 1, "withdrawn": ["id"]}
        assert path.read_bytes() == original
        raise OSError("disk failure")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="disk failure"):
        profile.withdraw(1, ["id"])
    assert path.read_bytes() == original
    assert not list(path.parent.glob("tmp*"))


def test_withdraw_rejects_state_the_plugin_cannot_read(tmp_path):
    profile = make_profile(tmp_path)
    path = profile.build() / "withdrawn.json"
    original = path.read_bytes()
    for revision, paths in [
        (True, []),
        (2**53, []),
        (1, "id"),
        (1, [""]),
        (1, [None]),
        (1, ["a" * 2**20]),
    ]:
        with pytest.raises(op.ProfileError):
            profile.withdraw(revision, paths)
    assert path.read_bytes() == original
    path.write_text("{}")
    with pytest.raises(op.ProfileError):
        profile.withdraw(1, [])
    assert path.read_text() == "{}"


def test_build_writes_a_private_profile(tmp_path):
    prof = make_profile(tmp_path)
    pdir = prof.build()
    cfg = json.loads((pdir / "openclaw.json").read_text())
    op.check(cfg)
    assert cfg["models"]["providers"]["ollama"]["baseUrl"] == "http://127.0.0.1:11434"
    assert cfg["agents"]["defaults"]["model"]["primary"] == "ollama/granite4:small-h"
    policy = Path(cfg["plugins"]["entries"]["openshell"]["config"]["policy"])
    assert policy.read_text() == "version: 1\n"
    assert stat.S_IMODE(policy.stat().st_mode) == 0o644 and policy.stat().st_nlink == 1
    assert stat.S_IMODE(pdir.stat().st_mode) == 0o700
    assert (pdir / "workspace" / "AGENTS.md").read_text() == op.AGENTS_MD.read_text()
    assert (pdir / "extensions" / "openshell" / "package.json").exists()
    wrap = Path(cfg["plugins"]["entries"]["openshell"]["config"]["command"])
    text = wrap.read_text()
    assert stat.S_IMODE(wrap.stat().st_mode) == 0o700
    assert "'" + str(prof.gateway.home) + "'" in text  # quoted, the path has a space
    assert "unset OPENSHELL_GATEWAY OPENSHELL_GATEWAY_ENDPOINT" in text
    keys: list[str] = []

    def walk(node):
        if isinstance(node, dict):
            keys.extend(k.lower() for k in node)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(cfg)
    assert keys, "the walk saw no keys"
    for word in ("apikey", "api_key", "token", "secret", "password", "auth"):
        assert not [k for k in keys if word in k], word


def test_build_twice_and_missing_plugin_refused(tmp_path):
    prof = make_profile(tmp_path)
    prof.build()
    with pytest.raises(op.ProfileError, match="already built"):
        prof.build()
    other = make_profile(tmp_path / "b" if (tmp_path / "b").mkdir() is None else tmp_path)
    (other.extensions / "openshell" / "package.json").unlink()
    (other.extensions / "openshell").rmdir()
    with pytest.raises(op.ProfileError, match="OpenShell plugin"):
        other.build()


def test_agents_md_keeps_the_picture_rules():
    text = op.AGENTS_MD.read_text()
    for phrase in ("Python 3", "never download", "openshell-request-access", "A person decides"):
        assert phrase in text


def test_agents_md_ends_the_job_when_the_picture_is_taken_back():
    text = " ".join(op.AGENTS_MD.read_text().split())
    assert "PICTURE_GONE or CUT" in text and "Run nothing else" in text
    assert "Rebuild the card" not in text and "The host rebuilds the card" in text


def test_agents_md_names_the_exact_commands():
    # A small local model ran invented commands (make-card, openshell-request-access) and
    # never read either SKILL.md (measured, LP13 run 2026-12-18). AGENTS.md is in every
    # prompt, so it carries the two exact commands the skills document.
    text = op.AGENTS_MD.read_text()
    make = "cd skills/make-card && python3 make_card.py --job <job id> --recipe <recipe id>"
    ask = (
        "python3 -B skills/openshell-request-access/ask_access.py"
        " --method GET --path <picture path>"
    )
    assert make in text and ask in text
    skill = (op.SKILLS / "make-card/SKILL.md").read_text()
    assert "python3 make_card.py --job <job_id> --recipe <recipe_id>" in skill
    access = (op.SKILLS / "openshell-request-access/SKILL.md").read_text()
    assert (
        "skills/openshell-request-access/ask_access.py" in access
        and "--method GET --path" in access
    )


def test_sandboxes_keeps_every_record_per_session(tmp_path, monkeypatch):
    prof = make_profile(tmp_path)
    listing = {
        "containers": [
            {
                "backendId": "openshell",
                "sessionKey": "agent:main:a:workspace:1",
                "containerName": "x",
            },
            {
                "backendId": "openshell",
                "sessionKey": "agent:main:a:workspace:2",
                "containerName": "y",
            },
            {
                "backendId": "openshell",
                "sessionKey": "agent:main:b:workspace:1",
                "containerName": "z",
            },
            {"backendId": "docker", "sessionKey": "agent:main:b:workspace:1", "containerName": "d"},
        ]
    }
    done = subprocess.CompletedProcess([], 0, stdout=json.dumps(listing), stderr="")
    monkeypatch.setattr(prof, "run", lambda *a, **k: done)
    assert prof.sandboxes() == {"agent:main:a": ["x", "y"], "agent:main:b": ["z"]}


def test_build_installs_every_skill_file_and_nothing_else(tmp_path):
    prof = make_profile(tmp_path)
    skills = prof.build() / "workspace" / "skills"
    want = sorted(
        p.relative_to(op.SKILLS).as_posix()
        for p in op.SKILLS.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"
    )
    got = sorted(p.relative_to(skills).as_posix() for p in skills.rglob("*") if p.is_file())
    assert want and got == want
    assert {"make-card/SKILL.md", "openshell-request-access/ask_access.py"} <= set(got)
    for rel in got:
        assert (skills / rel).read_bytes() == (op.SKILLS / rel).read_bytes()
    assert not any(p.is_symlink() for p in skills.rglob("*"))


def test_transcript_reads_one_session_in_order(tmp_path):
    prof = make_profile(tmp_path)
    pdir = prof.build()
    db = pdir / "agents/main/agent/openclaw-agent.sqlite"
    db.parent.mkdir(parents=True)
    packed = subprocess.run(
        ["zstd", "-q", "-c"], input=b'{"tool": "exec", "error": "denied"}', capture_output=True,
        check=True,
    ).stdout  # fmt: skip
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE transcript_events (session_id TEXT, seq INTEGER, created_at TEXT, "
        "message_role TEXT, event_json TEXT, event_zstd BLOB)"
    )
    con.executemany(
        "INSERT INTO transcript_events VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("s1", 2, "t2", "tool", None, packed),
            ("s2", 1, "t9", "user", '{"text": "other session"}', None),
            ("s1", 1, "t1", "assistant", '{"text": "hi"}', None),
        ],
    )
    con.commit()
    con.close()
    rows = prof.transcript("s1")
    assert [r["seq"] for r in rows] == [1, 2]
    assert rows[0]["event"] == {"text": "hi"} and rows[0]["message_role"] == "assistant"
    assert rows[1]["event"] == {"tool": "exec", "error": "denied"}
    assert {r["session_id"] for r in rows} == {"s1"}
    assert prof.transcript("missing") == []


def test_transcript_needs_a_built_profile(tmp_path):
    with pytest.raises(op.ProfileError):
        make_profile(tmp_path).transcript("s1")


def test_transcript_caps_each_event_and_the_event_count(tmp_path, monkeypatch):
    # Tool output in a transcript comes from inside the sandbox: a small compressed
    # blob must not expand without bound, and a session must not hold unbounded rows.
    monkeypatch.setattr(op, "TRANSCRIPT_EVENT_MAX", 4096)
    monkeypatch.setattr(op, "TRANSCRIPT_EVENTS_MAX", 3)
    prof = make_profile(tmp_path)
    pdir = prof.build()
    db = pdir / "agents/main/agent/openclaw-agent.sqlite"
    db.parent.mkdir(parents=True)
    bomb = subprocess.run(
        ["zstd", "-q", "-c"], input=b"a" * (2 << 20), capture_output=True, check=True
    ).stdout
    assert len(bomb) < 4096  # small on disk, 2 MiB expanded
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE transcript_events (session_id TEXT, seq INTEGER, created_at TEXT, "
        "message_role TEXT, event_json TEXT, event_zstd BLOB)"
    )
    rows = [("s1", 1, "t1", "tool", None, bomb), ("s1", 2, "t2", "tool", "x" * 5000, None)]
    rows += [("s1", n, f"t{n}", "user", json.dumps({"n": n}), None) for n in range(3, 9)]
    con.executemany("INSERT INTO transcript_events VALUES (?, ?, ?, ?, ?, ?)", rows)
    con.commit()
    con.close()
    got = prof.transcript("s1")
    assert got[0]["truncated"] is True and got[0]["event"] == "a" * 4096
    assert got[1]["truncated"] is True and got[1]["event"] == "x" * 4096
    assert got[2]["event"] == {"n": 3} and "truncated" not in got[2]
    assert got[3] == {
        "session_id": "s1",
        "transcript_truncated": True,
        "kept": 3,
        "reason": "events",
    }
    assert len(got) == 4


def test_transcript_marks_an_event_zstd_cannot_unpack(tmp_path):
    prof = make_profile(tmp_path)
    pdir = prof.build()
    db = pdir / "agents/main/agent/openclaw-agent.sqlite"
    db.parent.mkdir(parents=True)
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE transcript_events (session_id TEXT, seq INTEGER, created_at TEXT, "
        "message_role TEXT, event_json TEXT, event_zstd BLOB)"
    )
    con.execute("INSERT INTO transcript_events VALUES ('s1', 1, 't1', 'tool', NULL, x'00112233')")
    con.commit()
    con.close()
    (row,) = prof.transcript("s1")
    assert row["unpack_error"] is True and row["event"] is None


def test_transcript_flags_a_cut_multibyte_event(tmp_path, monkeypatch):
    # 3000 two-byte characters: the byte cap cuts it, though it decodes to fewer
    # characters than the cap. The cut must be flagged and never parsed as complete.
    monkeypatch.setattr(op, "TRANSCRIPT_EVENT_MAX", 4096)
    prof = make_profile(tmp_path)
    pdir = prof.build()
    db = pdir / "agents/main/agent/openclaw-agent.sqlite"
    db.parent.mkdir(parents=True)
    text = json.dumps({"out": "\u00e9" * 3000}, ensure_ascii=False).encode()
    packed = subprocess.run(
        ["zstd", "-q", "-c"], input=text, capture_output=True, check=True
    ).stdout
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE transcript_events (session_id TEXT, seq INTEGER, created_at TEXT, "
        "message_role TEXT, event_json TEXT, event_zstd BLOB)"
    )
    con.execute("INSERT INTO transcript_events VALUES ('s1', 1, 't1', 'tool', NULL, ?)", (packed,))
    con.commit()
    con.close()
    (row,) = prof.transcript("s1")
    assert row["truncated"] is True and isinstance(row["event"], str)
    # The kept text stays within the byte cap after decoding.
    assert len(row["event"].encode("utf-8")) <= 4096
    # The cut lands on a character boundary: no stray replacement character at the end.
    assert not row["event"].endswith("\ufffd")


def transcript_db(prof, rows):
    db = prof.build() / "agents/main/agent/openclaw-agent.sqlite"
    db.parent.mkdir(parents=True)
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE transcript_events (session_id TEXT, seq INTEGER, created_at TEXT, "
        "message_role TEXT, event_json TEXT, event_zstd BLOB)"
    )
    con.executemany("INSERT INTO transcript_events VALUES (?, ?, ?, ?, ?, ?)", rows)
    con.commit()
    con.close()


def transcript_db_add(prof, rows):
    con = sqlite3.connect(prof.dir / "agents/main/agent/openclaw-agent.sqlite")
    con.executemany("INSERT INTO transcript_events VALUES (?, ?, ?, ?, ?, ?)", rows)
    con.commit()
    con.close()


def test_transcript_keeps_the_head_of_a_value_under_the_load_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(op, "TRANSCRIPT_EVENT_MAX", 4096)
    prof = make_profile(tmp_path)
    transcript_db(prof, [("s1", 1, "t1", "tool", "y" * (1 << 20), None)])
    (row,) = prof.transcript("s1")
    assert row["truncated"] is True and row["event"] == "y" * 4096


def test_transcript_skips_a_value_over_the_load_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(op, "TRANSCRIPT_TEXT_MAX", 64)
    prof = make_profile(tmp_path)
    transcript_db(prof, [("s1", 1, "t1", "tool", "y" * 200, None)])
    (row,) = prof.transcript("s1")
    assert row["too_large"] is True and row["bytes"] == 200 and row["event"] is None


MEMORY_PROBE = r"""
import json, resource, sys
from pathlib import Path
from types import SimpleNamespace
sys.path.insert(0, sys.argv[1])
from services.broker import openclaw_profile as op

def peak():
    r = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return r if sys.platform == "darwin" else r * 1024

before = peak()
profile = SimpleNamespace(dir=Path(sys.argv[2]), model=op.ollama_route())
rows = op.HelperProfile.transcript(profile, "s1")
print(json.dumps({"delta": peak() - before, "rows": rows}))
"""


def test_transcript_process_memory_stays_bounded(tmp_path):
    # SQLite loads a whole value for most functions on it (CAST, substr). A 96 MiB text
    # and a 96 MiB blob must be skipped by size alone, in the whole process, not only in
    # Python objects (tracemalloc cannot see SQLite's own memory).
    prof = make_profile(tmp_path)
    big = 96 << 20
    transcript_db(
        prof,
        [("s1", 1, "t1", "tool", "y" * big, None), ("s1", 2, "t2", "tool", None, b"\0" * big)],
    )
    repo = Path(op.__file__).resolve().parents[2]
    out = subprocess.run(
        [sys.executable, "-I", "-c", MEMORY_PROBE, str(repo), str(prof.dir)],
        capture_output=True, text=True, timeout=120, check=True,
    )  # fmt: skip
    got = json.loads(out.stdout)
    first, second = got["rows"]
    assert first["too_large"] is True and first["bytes"] == big
    assert second["packed_too_large"] is True
    assert got["delta"] < 24 << 20, got["delta"]


def test_transcript_skips_a_packed_value_over_its_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(op, "TRANSCRIPT_PACKED_MAX", 64)
    prof = make_profile(tmp_path)
    transcript_db(prof, [("s1", 1, "t1", "tool", None, bytes(range(256)))])
    (row,) = prof.transcript("s1")
    assert row["packed_too_large"] is True and row["event"] is None


def test_transcript_stops_at_the_session_byte_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(op, "TRANSCRIPT_EVENT_MAX", 4096)
    monkeypatch.setattr(op, "TRANSCRIPT_SESSION_MAX", 10000)
    prof = make_profile(tmp_path)
    transcript_db(prof, [("s1", n, f"t{n}", "tool", "z" * 4000, None) for n in range(1, 6)])
    got = prof.transcript("s1")
    assert [r.get("seq") for r in got[:-1]] == [1, 2]
    assert got[-1] == {
        "session_id": "s1",
        "transcript_truncated": True,
        "kept": 2,
        "reason": "bytes",
    }


@pytest.mark.parametrize("char", ["a", "\u00e9", "\u20ac", "\U0001f600"])
def test_utf8_prefix_never_splits_a_character(char):
    data = ("x" + char * 9).encode("utf-8")
    width = len(char.encode("utf-8"))
    for limit in range(len(data) + 1):
        out = op._utf8_prefix(data, limit)
        assert data.startswith(out) and len(out) <= limit
        out.decode("utf-8")  # strict: raises if a character was split
        assert len(out) > limit - width


def test_transcript_keeps_deeply_nested_json_as_text(tmp_path):
    prof = make_profile(tmp_path)
    deep = "[" * 200000 + "]" * 200000
    transcript_db(prof, [("s1", 1, "t1", "tool", deep[:4000], None)])
    transcript_db_add(prof, [("s1", 2, "t2", "tool", "[" * 100000, None)])
    rows = prof.transcript("s1")
    assert [type(r["event"]) for r in rows] == [str, str]


def test_transcript_cut_of_a_compressed_event_ends_on_a_character(tmp_path, monkeypatch):
    # "x" then 4-byte characters: a 4096-byte cut leaves 3 bytes of a character dangling.
    monkeypatch.setattr(op, "TRANSCRIPT_EVENT_MAX", 4096)
    prof = make_profile(tmp_path)
    text = ("x" + "\U0001f600" * 2000).encode("utf-8")
    packed = subprocess.run(
        ["zstd", "-q", "-c"], input=text, capture_output=True, check=True
    ).stdout
    transcript_db(prof, [("s1", 1, "t1", "tool", None, packed)])
    (row,) = prof.transcript("s1")
    assert row["truncated"] is True and row["event"] == "x" + "\U0001f600" * 1023


def test_transcript_sizes_text_stored_in_the_compressed_column_by_bytes(tmp_path, monkeypatch):
    # 40 two-byte characters: 40 characters but 80 bytes. length() would count characters.
    monkeypatch.setattr(op, "TRANSCRIPT_PACKED_MAX", 64)
    prof = make_profile(tmp_path)
    transcript_db(prof, [("s1", 1, "t1", "tool", None, "\u00e9" * 40)])
    (row,) = prof.transcript("s1")
    assert row["packed_too_large"] is True


def test_transcript_keeps_both_rows_that_share_a_seq(tmp_path):
    # OpenClaw's key forbids this, but the reader must not merge or drop rows if it happens.
    prof = make_profile(tmp_path)
    transcript_db(
        prof, [("s1", 7, "t1", "tool", '{"n": 1}', None), ("s1", 7, "t2", "tool", '{"n": 2}', None)]
    )
    assert sorted(r["event"]["n"] for r in prof.transcript("s1")) == [1, 2]


def test_transcript_marks_a_row_that_vanished_before_its_load(tmp_path):
    prof = make_profile(tmp_path)
    transcript_db(prof, [("s1", 1, "t1", "tool", '{"n": 1}', None)])
    con = sqlite3.connect(prof.dir / "agents/main/agent/openclaw-agent.sqlite")
    try:
        assert op._load_value(con, "event_json", 10**6, 999) is None
    finally:
        con.close()


REAL_SCHEMA = """CREATE TABLE IF NOT EXISTS transcript_events (
  session_id TEXT NOT NULL,
  seq INTEGER NOT NULL,
  event_json TEXT,
  created_at INTEGER NOT NULL,
  event_zstd BLOB,
  event_utf8_bytes INTEGER CHECK (event_utf8_bytes IS NULL OR event_utf8_bytes >= 0),
  navigation_json TEXT,
  navigation_type TEXT,
  navigation_custom_type TEXT,
  navigation_display INTEGER NOT NULL DEFAULT 0,
  message_role TEXT,
  navigation_last_type TEXT,
  navigation_last_custom_type TEXT,
  navigation_valid INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY (session_id, seq)
)"""


def test_transcript_reads_the_real_openclaw_schema(tmp_path):
    # Columns and key as OpenClaw 2026.12.14 creates them (openclaw-agent-schema bundle).
    prof = make_profile(tmp_path)
    db = prof.build() / "agents/main/agent/openclaw-agent.sqlite"
    db.parent.mkdir(parents=True)
    packed = subprocess.run(
        ["zstd", "-q", "-c"], input=b'{"tool": "exec"}', capture_output=True, check=True
    ).stdout
    con = sqlite3.connect(db)
    con.execute(REAL_SCHEMA)
    con.execute(
        "INSERT INTO transcript_events (session_id, seq, event_json, created_at, message_role) "
        "VALUES ('s1', 1, '{\"text\": \"hi\"}', 100, 'assistant')"
    )
    con.execute(
        "INSERT INTO transcript_events (session_id, seq, event_zstd, event_utf8_bytes, "
        "created_at, message_role) VALUES ('s1', 2, ?, 16, 101, 'tool')",
        (packed,),
    )
    con.commit()
    con.close()
    rows = prof.transcript("s1")
    assert [r["event"] for r in rows] == [{"text": "hi"}, {"tool": "exec"}]


LOCAL_BUSY = (
    "Another local OpenClaw command (PID 123) is using your data. "
    "Wait for it to finish, then try again."
)
LEASE_BUSY = (
    "An update lease is held on /tmp/openclaw.sqlite "
    "by a live process on this host; retry when it finishes."
)


def busy_cli(tmp_path, monkeypatch, message, *, once=False, code=1, started=False):
    from types import SimpleNamespace

    prof = make_profile(tmp_path)
    prof.build()
    error = {"ok": False, "error": {"type": "cli_error", "message": message}}
    stdout = json.dumps(error | {"payloads": [{"text": message}]} if started else error)
    stderr = message if message == LEASE_BUSY else ""
    prof.openclaw.write_text(
        f"""#!{sys.executable} -B
import sys
from pathlib import Path
calls = Path(__file__).with_name("calls")
with calls.open("a") as stream:
    print("call", file=stream)
if {once} and len(calls.read_text().splitlines()) > 1:
    print('{{"containers":[]}}')
    sys.exit(0)
print({stdout if not stderr else ""!r})
print({stderr!r}, file=sys.stderr)
sys.exit({code})
"""
    )
    prof.openclaw.chmod(0o700)
    waits = []
    clock = SimpleNamespace(monotonic=lambda: sum(waits), sleep=waits.append)
    monkeypatch.setattr(op, "time", clock, raising=False)
    return prof, waits


@pytest.mark.parametrize("message", [LOCAL_BUSY, LEASE_BUSY])
def test_retry_only_a_refused_command(tmp_path, monkeypatch, message):
    prof, waits = busy_cli(tmp_path, monkeypatch, message, once=True)
    if message == LOCAL_BUSY:
        assert prof.agent_turn("agent:main:a", "job").returncode == 0
    else:
        assert prof.sandboxes() == {}
    assert len(waits) == 1 and waits[0] > 0


@pytest.mark.parametrize("message", [LOCAL_BUSY, LEASE_BUSY])
def test_refusal_has_a_deadline(tmp_path, monkeypatch, message):
    prof, waits = busy_cli(tmp_path, monkeypatch, message)
    with pytest.raises(op.ProfileError) as caught:
        prof.agent_turn("agent:main:a", "job")
    assert message in str(caught.value)
    assert 0 < waits[0] < waits[1] and sum(waits) == 60


@pytest.mark.parametrize("code,started", [(2, False), (1, True)])
def test_other_turn_failures_are_never_replayed(tmp_path, monkeypatch, code, started):
    prof, waits = busy_cli(tmp_path, monkeypatch, LOCAL_BUSY, code=code, started=started)
    assert prof.agent_turn("agent:main:a", "job").returncode == code
    assert not waits
    assert (tmp_path / "calls").read_text().splitlines() == ["call"]


@pytest.mark.parametrize("command", ["list", "explain"])
def test_sandbox_failure_keeps_stderr_tail(tmp_path, monkeypatch, command):
    prof = make_profile(tmp_path)
    out = subprocess.CompletedProcess([], 1, "", "prefix" + "e" * 400)
    monkeypatch.setattr(prof, "run", lambda *a, **k: out)
    with pytest.raises(op.ProfileError) as caught:
        if command == "explain":
            prof.explain("agent:main:a")
        else:
            prof.sandboxes()
    assert str(caught.value) == f"sandbox {command} failed (exit 1): " + "e" * 400


def talking_profile(tmp_path, script):
    """A profile whose OpenClaw is a real process, so stopping it is real too."""
    prof = make_profile(tmp_path)
    prof.build()
    prof.openclaw.write_text("#!/bin/sh\n" + script)
    prof.openclaw.chmod(0o700)
    return prof


def wait_for(path):
    end = time.monotonic() + 10
    while not path.exists() and time.monotonic() < end:
        time.sleep(0.02)
    assert path.exists()


def stopped_after(prof, ready):
    """Stop a running turn and return how long it took to end."""
    with ThreadPoolExecutor(1) as pool:
        turn = pool.submit(prof.agent_turn, "agent:main:elf", "make a card")
        wait_for(ready)
        began = time.monotonic()
        prof.stop_turn()
        with pytest.raises(op.TurnStopped, match="the host stopped this turn"):
            turn.result(timeout=10)
        return time.monotonic() - began


def test_a_stopped_turn_may_end_by_itself_first(tmp_path, monkeypatch):
    monkeypatch.setattr(op, "STOP_GRACE", 1.0)
    ready, cleaned = tmp_path / "ready", tmp_path / "cleaned"
    trap = f"trap ': > \"{cleaned}\"; exit 1' TERM\n"
    prof = talking_profile(tmp_path, f"{trap}: > '{ready}'\nwhile :; do sleep 0.05; done\n")
    assert stopped_after(prof, ready) < 3
    assert cleaned.exists()


def test_a_turn_that_ignores_the_stop_is_killed_with_its_children(tmp_path, monkeypatch):
    monkeypatch.setattr(op, "STOP_GRACE", 0.5)
    ready, late = tmp_path / "ready", tmp_path / "late"
    script = f"trap '' TERM\n(sleep 2; : > '{late}') &\n: > '{ready}'\nsleep 60\nsleep 60\n"
    assert 0.5 <= stopped_after(talking_profile(tmp_path, script), ready) < 2
    time.sleep(2)
    assert not late.exists()


def test_a_child_outside_the_group_cannot_hold_the_turn_open(tmp_path, monkeypatch):
    monkeypatch.setattr(op, "STOP_GRACE", 0.5)
    pid = tmp_path / "pid"
    child = (
        "import pathlib, subprocess; "
        "p = subprocess.Popen(['sleep', '30'], start_new_session=True); "
        f"q = pathlib.Path({str(pid)!r} + '.new'); q.write_text(str(p.pid)); q.rename({str(pid)!r})"
    )
    prof = talking_profile(tmp_path, f'{sys.executable} -c "{child}"\nsleep 60\n')
    try:
        assert stopped_after(prof, pid) < 5
    finally:
        os.kill(int(pid.read_text()), signal.SIGKILL)


def test_a_turn_that_finished_first_stands(tmp_path):
    ended = tmp_path / "ended"
    prof = talking_profile(tmp_path, f"echo '{{}}'\n: > '{ended}'\n")
    # The stop comes when the turn is over. A slow start on a busy machine is not a stop.
    late = Mock(is_set=ended.exists)
    out = op._run_turn([str(prof.openclaw)], stop=late, timeout=10)
    assert late.is_set()
    assert (out.returncode, out.stdout) == (0, "{}\n")


def test_stopping_touches_only_a_running_turn(tmp_path):
    ready = tmp_path / "ready"
    prof = talking_profile(tmp_path, f": > '{ready}'\nsleep 0.5\necho '{{}}'\n")
    with ThreadPoolExecutor(1) as pool:
        listing = pool.submit(prof.run, "sandbox", "list")
        wait_for(ready)
        prof.stop_turn()
        assert listing.result(timeout=10).returncode == 0
    # A stop that found nothing to end does not spoil the next turn.
    assert prof.agent_turn("agent:main:elf", "make a card").stdout == "{}\n"


def test_a_stop_between_two_tries_of_one_turn_counts(tmp_path, monkeypatch):
    prof = talking_profile(tmp_path, "exit 1\n")
    monkeypatch.setattr(op, "_lock_refusal", lambda out: "busy")
    monkeypatch.setattr(op.time, "sleep", lambda seconds: prof.stop_turn())
    with pytest.raises(op.TurnStopped):
        prof.agent_turn("agent:main:elf", "make a card")


def test_a_turn_past_its_own_time_limit_leaves_no_process(tmp_path):
    late = tmp_path / "late"
    prof = talking_profile(tmp_path, f"(sleep 2; : > '{late}') &\nsleep 60\n")
    with pytest.raises(subprocess.TimeoutExpired) as ended:
        prof.run("agent", timeout=0.5)
    assert ended.value.timeout == 0.5 and ended.value.output is None
    time.sleep(2.2)
    assert not late.exists()


def test_broken_text_in_the_output_is_not_an_error(tmp_path):
    # A decoding error would carry the raw output past the scrubbing.
    prof = talking_profile(tmp_path, "printf 'ok \\303'\n")
    assert prof.agent_turn("agent:main:elf", "make a card").stdout == "ok \ufffd"
