import select
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from services.ledger.ledger import Ledger
from tests.ledger.helpers import A, B, rows


@pytest.mark.parametrize(
    "point,state,authorized",
    [
        ("after_render", "collect", False),
        ("after_collect", "deliver", False),
        ("inside_authorize", "deliver", False),
        ("after_authorize", "deliver", True),
        ("inside_send", "deliver", True),
        ("inside_take_back", "deliver", True),
    ],
)
def test_worker_killed_then_restarted(tmp_path, point, state, authorized):
    path = tmp_path / "work.sqlite"
    root = Path(__file__).resolve().parents[2]
    worker = [sys.executable, "-B", "-m", "tests.ledger.worker", str(path)]
    with closing(Ledger(path)) as owner:
        owner.pin_recipe("family", A, '{"template":"clean"}')
        owner.grant(A)
        before = owner.grant(B)
        old = owner.queue("family", [A, B], before)
        owner.db.execute("PRAGMA busy_timeout=0")
        with subprocess.Popen(
            [*worker, point, str(old)],
            cwd=root,
            text=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        ) as child:
            try:
                assert select.select([child.stdout], [], [], 10)[0]
                assert child.stdout.readline().strip() == "paused"
                if point.startswith("inside_"):
                    # The writer really holds the lock. No partial state is visible.
                    with pytest.raises(sqlite3.OperationalError) as error:
                        owner.take_back(A)
                    assert error.value.sqlite_errorcode == sqlite3.SQLITE_BUSY
                    assert owner.revision == before
            finally:
                child.kill()
                child.wait(timeout=10)
            assert child.returncode == -signal.SIGKILL

        assert rows(owner, "SELECT state FROM versions") == [(state,)]
        assert rows(owner, "SELECT kind FROM events WHERE kind='authorize'") == (
            [("authorize",)] if authorized else []
        )
        assert rows(owner, "SELECT kind FROM events WHERE kind='send'") == []
        assert owner.revision == before
        withdrawal = owner.take_back(A).revision
        assert withdrawal == before + 1
        assert owner.take_back(A).revision == withdrawal
        assert rows(owner, "SELECT stage,replaces FROM jobs") == [("render", old)]
        owner.restore(A, withdrawal)

    restarted = subprocess.run(
        [*worker, "recover", str(old)],
        cwd=root,
        text=True,
        stdout=subprocess.PIPE,
        timeout=10,
        check=True,
    )
    assert restarted.stdout.strip() == "recovered"
    with closing(Ledger(path)) as db:
        assert rows(db, "PRAGMA integrity_check") == [("ok",)]
        assert rows(db, "PRAGMA foreign_key_check") == []
        assert rows(db, "SELECT state,replaces FROM versions ORDER BY id") == [
            ("superseded", None),
            ("sent", old),
        ]
        assert rows(db, "SELECT version FROM jobs") == []
        assert rows(
            db,
            """SELECT v.replaces FROM events e JOIN versions v
                           ON e.version=v.id WHERE e.kind='send'""",
        ) == [(old,)]
        report = db.accounting(A, withdrawal)
        assert report["N"] == report["K"] == 1
        assert report["pending"] == report["failed"] == report["F"] == 0
        assert report["rows"][0]["old_version_id"] == old
        assert report["D"] == 0
