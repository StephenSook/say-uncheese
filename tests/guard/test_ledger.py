import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest

from services.ledger import Ledger


def test_two_cli_writers_and_restore(tmp_path):
    cli = ["-m", "services.guard.ledger_adapter", "--ledger", tmp_path / "ledger.db"]

    def run(*args):
        return json.loads(subprocess.check_output([sys.executable, "-B", *cli, *args]))

    ready = Barrier(2)

    def withdraw(path):
        ready.wait(timeout=5)
        return run("withdraw", "media.example", "443", "GET", path, "--reason", "owner choice")

    with ThreadPoolExecutor(max_workers=2) as pool:
        events = list(pool.map(withdraw, ("/first", "/second")))
    assert sorted(e["revision"] for e in events) == [1, 2]
    assert {e["id"] for e in events} == {"w-1", "w-2"}
    result = run("list")
    assert result["revision"] == 2
    assert result["active"] == ["w-1", "w-2"]
    assert {e["rule"]["path"] for e in result["history"]} == {"/first", "/second"}
    restored = run("restore", "w-1", "--reason", "owner consent")
    assert restored == {"action": "restore", "id": "w-1", "reason": "owner consent", "revision": 3}
    assert run("list")["active"] == ["w-2"]


def test_owner_uses_product_ledger(tmp_path):
    path = tmp_path / "work.db"
    asset = "a" * 64
    cli = [sys.executable, "-B", "-m", "services.guard.ledger_adapter", "--ledger", path]
    with closing(Ledger(path)) as workshop:
        workshop.grant(asset)
        args = [
            "withdraw",
            "media.example",
            "443",
            "GET",
            "/photo",
            "--asset-id",
            asset,
            "--reason",
            "owner choice",
        ]
        event = json.loads(subprocess.check_output([*cli, *args]))
        assert event["asset_id"] == asset
        assert workshop.list_withdrawn() == [
            dict(
                host="media.example",
                port=443,
                method="GET",
                path="/photo",
                asset_id=asset,
                withdrawal_revision=workshop.revision,
                binary="",
            )
        ]
        assert subprocess.run([*cli, *args], check=False).returncode != 0
        assert json.loads(subprocess.check_output([*cli, "list"]))["history"] == [event]
        subprocess.run([*cli, "restore", event["id"], "--reason", "allowed"], check=True)
        assert workshop.list_withdrawn() == []
        assert workshop.grant(asset) == workshop.revision


def test_restore_tracks_product_revision(tmp_path):
    from services.guard import ledger_adapter as ledger

    path = tmp_path / "ledger.db"
    asset = "b" * 64
    rule = dict(host="photos.invalid", port=443, method="GET", path="/photo", binary="")
    with closing(Ledger(path)) as workshop:
        workshop.grant(asset)
        first = workshop.take_back(asset, rules=[rule, dict(rule, path="/small")])
        with ledger.locked(path) as snapshot:
            (key,) = snapshot.rules
            assert {r.path for r in snapshot.rules[key]} == {"/photo", "/small"}
        workshop.restore(asset, first.revision)
        second = workshop.take_back(asset, rule=rule)
        with pytest.raises(ValueError):
            ledger.change(path, "restore", "late", rule_id=key)
        assert workshop.list_withdrawn()[0]["withdrawal_revision"] == second.revision


def test_lost_database_cannot_be_recreated_by_owner(tmp_path):
    from services.guard import ledger_adapter as ledger

    path = tmp_path / "ledger.db"
    rule = ledger.Rule("media.example", 443, "GET", "/photo")
    ledger.change(path, "withdraw", "disable", rule=rule)
    path.unlink()
    with pytest.raises(OSError):
        ledger.change(path, "withdraw", "disable", rule=rule)
    assert not path.exists()


def test_list_fresh_ledger(tmp_path):
    cli = [sys.executable, "-B", "-m", "services.guard.ledger_adapter"]
    result = subprocess.check_output([*cli, "--ledger", tmp_path / "new.db", "list"])
    assert json.loads(result) == {"revision": 0, "active": [], "history": []}


def test_owner_cannot_reinitialize_truncated_database(tmp_path):
    from services.guard import ledger_adapter as ledger

    path = tmp_path / "ledger.db"
    rule = ledger.Rule("media.example", 443, "GET", "/photo")
    ledger.change(path, "withdraw", "disable", rule=rule)
    path.write_bytes(b"")
    with pytest.raises(OSError):
        ledger.change(path, "withdraw", "disable", rule=rule)


@pytest.mark.parametrize("field,value", [("id", "w-4"), ("revision", 4), ("reason", "")])
def test_corrupt_owner_history_fails_closed(tmp_path, field, value):
    from services.guard import ledger_adapter as ledger

    path = tmp_path / "ledger.db"
    rule = ledger.Rule("media.example", 443, "GET", "/photo")
    event = ledger.change(path, "withdraw", "disable", rule=rule)
    event[field] = value
    with closing(Ledger(path)) as workshop:
        workshop.db.execute("UPDATE guard_history SET event=?", (json.dumps(event),))
        with pytest.raises(ValueError, match="owner history"), ledger.locked(path):
            pass
