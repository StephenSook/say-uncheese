import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event

import pytest

from services.ledger.ledger import Denied, Fence, Ledger
from tests.ledger.helpers import A, B, draw, ready, rows, verify_draw


@pytest.fixture
def ledger(tmp_path):
    with closing(Ledger(tmp_path / "work.sqlite", verify_release=verify_draw)) as db:
        db.pin_recipe("same", B, '{"template":"clean"}')
        db.pin_recipe("family", B, '{"template":"clean"}')
        assert rows(db, "PRAGMA journal_mode") == [("wal",)]
        db.grant(A)
        yield db


def test_withdraw_then_restore_needs_fresh_version(ledger):
    initial = ledger.revision
    old = ready(ledger)
    fence = ledger.authorize(old, initial)
    withdrawn = ledger.take_back(A).revision
    with pytest.raises(Denied):
        ledger.grant(A)
    with pytest.raises(Denied):
        ledger.queue("family", [A], withdrawn)
    restored = ledger.restore(A, withdrawn)
    assert initial < withdrawn < restored
    with pytest.raises(Denied):
        ledger.queue("family", [A], initial)
    with pytest.raises(Denied):
        ledger.send(old, fence)
    with pytest.raises(Denied):
        ledger.authorize(old, restored)
    new = ready(ledger)
    assert ledger.send(new, ledger.authorize(new, restored)) == draw([A])
    later = ledger.take_back(A).revision
    with pytest.raises(Denied):
        ledger.restore(A, withdrawn)
    assert ledger.revision == later
    assert rows(ledger, "SELECT state FROM versions WHERE id=?", new) == [("sent",)]
    assert rows(ledger, "SELECT replaces FROM jobs") == [(old,)]


def test_recheck_manifest_even_if_stage_is_wrong(ledger):
    old = ready(ledger)
    withdrawn = ledger.take_back(A).revision
    # Fault injection isolates the manifest check from the superseded check.
    ledger.db.execute("UPDATE versions SET state='deliver' WHERE id=?", (old,))
    with pytest.raises(Denied):
        ledger.authorize(old, withdrawn)
    restored = ledger.restore(A, withdrawn)
    with pytest.raises(Denied):
        ledger.authorize(old, restored)
    assert not rows(ledger, "SELECT seq FROM events WHERE kind='authorize'")


def test_send_rechecks_each_grant_after_authorization(ledger):
    revision = ledger.grant(B)
    card = ready(ledger, [A, B])
    fence = ledger.authorize(card, revision)
    changed = ledger.db.execute(
        "UPDATE dependencies SET grant_revision=grant_revision+1 WHERE version=? AND asset=?",
        (card, B),
    )
    assert changed.rowcount == 1 and ledger.revision == fence.revision
    with pytest.raises(Denied, match="invalid grant"):
        ledger.send(card, fence)
    assert not ledger.sent_versions(A)


def test_fence_requires_record_and_current_revision(ledger):
    card = ready(ledger)
    rev = ledger.revision
    with pytest.raises(Denied):
        ledger.send(card, Fence(card, rev))
    fence = ledger.authorize(card, rev)
    assert ledger.authorize(card, rev) == fence
    assert rows(ledger, "SELECT version FROM events WHERE kind='authorize'") == [(card,)]
    ledger.grant(B)
    with pytest.raises(Denied):
        ledger.authorize(card, rev)
    with pytest.raises(Denied):
        ledger.send(card, fence)
    fresh = ledger.authorize(card, ledger.revision)
    assert ledger.send(card, fresh) == draw([A])
    with pytest.raises(Denied):
        ledger.send(card, fresh)
    ledger.take_back(A)
    assert ledger.sent_versions(A) == [card]
    assert rows(ledger, "SELECT state FROM versions") == [("sent",)]
    assert rows(ledger, "SELECT version FROM jobs") == []


def test_render_finishes_after_withdrawal_and_restore(ledger, tmp_path):
    old = ledger.queue("holiday", [A], ledger.revision)

    def slow_renderer(inputs):
        with closing(Ledger(tmp_path / "work.sqlite")) as other:
            other.restore(A, other.take_back(A).revision)
        return draw(inputs)

    with pytest.raises(Denied):
        ledger.render(old, slow_renderer)
    assert rows(ledger, "SELECT state,candidate FROM versions WHERE id=?", old) == [
        ("superseded", None)
    ]
    assert rows(ledger, "SELECT replaces FROM jobs") == [(old,)]


def test_batch_rollback_retries_and_cascading_rebuilds(ledger):
    rev = ledger.grant(B)
    first = ledger.queue("same", [A, B, A], rev)
    second = ready(ledger, [A, B], "same")
    unrelated = ready(ledger, [B])
    snapshot = list(ledger.db.iterdump())
    ledger.db.execute("""
        CREATE TEMP TRIGGER fail_second BEFORE INSERT ON versions
        WHEN NEW.replaces IS NOT NULL AND EXISTS (
            SELECT 1 FROM versions WHERE replaces IS NOT NULL
        )
        BEGIN SELECT RAISE(ABORT,'second rebuild'); END
    """)
    with pytest.raises(sqlite3.IntegrityError, match="second rebuild"):
        ledger.take_back(A)
    assert list(ledger.db.iterdump()) == snapshot
    ledger.db.execute("DROP TRIGGER fail_second")
    withdrawal = ledger.take_back(A).revision
    assert ledger.take_back(A).revision == withdrawal
    assert rows(ledger, "SELECT stage FROM jobs WHERE version=?", unrelated) == [("deliver",)]
    replacements = rows(ledger, "SELECT replaces,version FROM jobs WHERE stage='render'")
    assert sorted(old for old, _ in replacements) == [first, second]
    for _, new in replacements:
        assert ledger.manifest(new) == (B,)

    ledger.take_back(B)
    pending = rows(ledger, "SELECT replaces,version FROM jobs")
    assert sorted(old for old, _ in pending) == sorted([unrelated, *(v for _, v in replacements)])
    for _, v in pending:
        assert ledger.manifest(v) == ()
        ledger.render(v, draw)
        ledger.collect(v)
        fence = ledger.authorize(v, ledger.revision)
        assert ledger.send(v, fence) == draw([])
    assert rows(ledger, "SELECT version FROM jobs") == []


def test_invalid_inputs_do_not_leave_jobs(ledger):
    for asset in (A.upper(), A[:-1], "z" * len(A)):
        with pytest.raises(ValueError):
            ledger.queue("invalid", [asset], ledger.revision)
    with pytest.raises(Denied):
        ledger.queue("unknown", [A, B], ledger.revision)
    assert rows(ledger, "SELECT kind FROM events") == [("grant",)]
    assert rows(ledger, "SELECT id FROM versions") == []
    v = ledger.queue("retry", [A], ledger.revision)
    with pytest.raises(ValueError):
        ledger.render(v, lambda inputs: b"")
    ledger.render(v, draw)
    assert rows(ledger, "SELECT stage FROM jobs") == [("collect",)]


@pytest.mark.parametrize("stage", ["collect", "send"])
def test_altered_bytes_are_withheld(ledger, stage):
    v = ledger.queue("candidate", [A], ledger.revision)
    ledger.render(v, draw)
    if stage == "send":
        ledger.collect(v)
        fence = ledger.authorize(v, ledger.revision)
    ledger.db.execute("UPDATE versions SET candidate=?", (b"different",))
    with pytest.raises(Denied, match="digest mismatch"):
        if stage == "send":
            ledger.send(v, fence)
        else:
            ledger.collect(v)
    assert not rows(ledger, "SELECT version FROM events WHERE kind='send'")


@pytest.mark.parametrize("first", ["withdraw", "send"])
def test_competing_writers(ledger, tmp_path, first):
    """Hold the first write open until the second connection tries to write."""
    v = ready(ledger)
    fence = ledger.authorize(v, ledger.revision)
    locked, contending = Event(), Event()

    def second_writer():
        with closing(Ledger(tmp_path / "work.sqlite")) as other:
            assert locked.wait(5)

            def trace(sql):
                if sql == "BEGIN IMMEDIATE":
                    contending.set()

            other.db.set_trace_callback(trace)
            if first == "withdraw":
                with pytest.raises(Denied):
                    other.send(v, fence)
            else:
                other.take_back(A)

    def wait_for_competitor():
        locked.set()
        if not contending.wait(5):
            raise RuntimeError("Second writer did not start")

    ledger.db.create_function("hold_writer", 0, wait_for_competitor)
    ledger.db.execute(f"""
        CREATE TEMP TRIGGER hold AFTER INSERT ON events WHEN NEW.kind='{first}'
        BEGIN SELECT hold_writer(); END
    """)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(second_writer)
        if first == "withdraw":
            ledger.take_back(A)
        else:
            assert ledger.send(v, fence) == draw([A])
        future.result(timeout=10)
    assert contending.is_set()
    assert rows(
        ledger, "SELECT kind FROM events WHERE kind IN ('withdraw','send') ORDER BY seq"
    ) == ([("withdraw",)] if first == "withdraw" else [("send",), ("withdraw",)])
    assert rows(ledger, "SELECT replaces FROM jobs") == ([(v,)] if first == "withdraw" else [])
    report = ledger.accounting(A, ledger.revision)
    assert report["N"] == (1 if first == "withdraw" else 0)
    assert report["D"] == 0


def test_version_digest_is_none_before_render_and_the_card_digest_after(ledger):
    from hashlib import sha256

    version = ledger.queue("family", (A,), ledger.revision)
    assert ledger.version_digest(version) is None
    ledger.render(version, draw)
    assert ledger.version_digest(version) == sha256(draw(ledger.manifest(version))).hexdigest()
    assert ledger.version_digest(version + 1000) is None
    with pytest.raises(ValueError):
        ledger.version_digest(0)


def test_holding_writes_keeps_a_restore_out_until_released(ledger, tmp_path):
    rev = ledger.take_back(A).revision
    with closing(Ledger(tmp_path / "work.sqlite")) as other:
        other.db.execute("PRAGMA busy_timeout=50")
        with ledger.holding_writes():
            assert ledger.revision == rev  # reads still work inside
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                other.restore(A, rev)
        other.restore(A, rev)  # released: the restore lands
