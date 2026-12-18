"""Release decisions and evidence must hold for direct ledger callers too."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from hashlib import sha256

import pytest

from services.ledger import Denied, Ledger
from tests.ledger.helpers import A, B, draw, legacy_send, legacy_workshop, ready, rows


@pytest.fixture
def ledger(tmp_path):
    with closing(Ledger(tmp_path / "work.sqlite")) as db:
        yield db


def replacement(db):
    db.grant(A)
    old = ready(db)
    [new] = db.take_back(A).replacements
    db.render(new, draw)
    db.collect(new)
    return old, new, db.authorize(new, db.revision)


@pytest.mark.parametrize("legacy", [False, True])
def test_release_protocol_requires_positive_sent_check(tmp_path, legacy):
    path = tmp_path / "protocol.sqlite"
    if legacy:
        legacy_workshop(path)
    with closing(Ledger(path)) as db:
        if legacy:
            assert rows(db, "SELECT release_check, release_protocol FROM versions WHERE id=2") == [
                (1, None)
            ]
        version = ready(db, [])
        mark = "UPDATE versions SET release_protocol='host-render-v2' WHERE id=?"
        with pytest.raises(sqlite3.IntegrityError):
            db.db.execute(mark, (version,))
        db.send(version, db.authorize(version, db.revision))
        with pytest.raises(sqlite3.IntegrityError):
            db.db.execute(mark, (version,))
        db.record_release_check(version, False)
        with pytest.raises(sqlite3.IntegrityError):
            db.db.execute(mark, (version,))
    with closing(Ledger(path)) as reader:
        assert rows(reader, "SELECT release_protocol FROM versions WHERE id=?", version) == [
            (None,)
        ]


def test_legacy_send_cannot_be_certified_after_release(ledger):
    _, new, fence = replacement(ledger)
    legacy_send(ledger, new)
    with pytest.raises(Denied):
        ledger.record_release_check(new, passed=True)
    report = ledger.accounting(A, fence.revision)
    assert report["K"] == 0
    assert report["rows"][0]["status"] == "pending"
    assert report["rows"][0]["release_check"] is None
    ledger.record_release_check(new, passed=False)
    assert ledger.accounting(A, fence.revision)["rows"][0]["status"] == "failed"


def test_replacement_send_requires_only_the_stored_digest(ledger):
    _, new, fence = replacement(ledger)
    with pytest.raises(Denied):
        ledger.send(new, fence)
    with pytest.raises(Denied):
        ledger.send(new, fence, host_checked_digest=A)
    digest = ledger.version_digest(new)
    assert ledger.send(new, fence, host_checked_digest=digest) == draw([])


@pytest.mark.parametrize("kwargs", [{}, {"host_checked_digest": A}])
def test_unverified_replacement_commits_nothing(ledger, kwargs):
    _, new, fence = replacement(ledger)
    before = list(ledger.db.iterdump())
    with pytest.raises(Denied, match="^Unverified replacement$"):
        ledger.send(new, fence, **kwargs)
    assert list(ledger.db.iterdump()) == before
    assert not rows(ledger, "SELECT seq FROM events WHERE kind='send'")
    assert not rows(ledger, "SELECT * FROM releases")


def test_original_rejects_wrong_digest(ledger):
    version = ready(ledger, [])
    fence = ledger.authorize(version, ledger.revision)
    with pytest.raises(Denied, match="digest"):
        ledger.send(version, fence, host_checked_digest=A)
    assert ledger.releases() == []
    assert ledger.send(version, fence) == draw([])


def test_send_checks_and_clears_failure_atomically(ledger):
    old, new, fence = replacement(ledger)
    ledger.mark_failed(new)
    ledger.mark_failed(new)
    assert ledger.accounting(A, fence.revision)["F"] == 1
    assert ledger.release_state(old) == ledger.release_state(new) == "not rebuilt"
    digest = sha256(draw([])).hexdigest()
    assert ledger.send(new, fence, host_checked_digest=digest) == draw([])
    report = ledger.accounting(A, fence.revision)
    assert report["rows"][0]["release_check"] is True
    assert report["K"] == 1 and report["F"] == 0
    assert not rows(ledger, "SELECT * FROM failed_builds")
    assert ledger.release_state(old) == ledger.release_state(new) == "rebuilt"
    with pytest.raises(Denied):
        ledger.mark_failed(new)


def test_failed_evidence_write_restores_job_and_failure(ledger):
    _, new, fence = replacement(ledger)
    ledger.mark_failed(new)
    ledger.db.execute("""
        CREATE TEMP TRIGGER interrupt BEFORE INSERT ON releases
        BEGIN SELECT RAISE(ABORT, 'evidence failed'); END
    """)
    before = list(ledger.db.iterdump())
    with pytest.raises(sqlite3.IntegrityError, match="evidence failed"):
        ledger.send(new, fence, host_checked_digest=sha256(draw([])).hexdigest())
    assert list(ledger.db.iterdump()) == before


def test_releases_in_send_order_across_reopen(ledger, tmp_path):
    first, second = ready(ledger, []), ready(ledger, [])
    start = datetime.now(UTC)
    initial = ledger.revision
    ledger.send(second, ledger.authorize(second, initial))
    later = ledger.grant(B)
    fence = ledger.authorize(first, later)
    ledger.send(first, fence, host_checked_digest=sha256(draw([])).hexdigest())
    end = datetime.now(UTC)
    with closing(Ledger(tmp_path / "work.sqlite")) as reader:
        evidence = reader.releases()
        assert reader.release_state(first) == "already sent"
    assert [(version, rev) for version, rev, _ in evidence] == [(second, initial), (first, later)]
    for _, _, stamp in evidence:
        when = datetime.fromisoformat(stamp)
        assert when.tzinfo == UTC and start <= when <= end


def test_only_pending_replacements_can_fail(ledger):
    ledger.grant(A)
    ledger.grant(B)
    old = ready(ledger, [A, B])
    with pytest.raises(Denied):
        ledger.mark_failed(old)
    with pytest.raises(Denied):
        ledger.mark_failed(-1)
    [middle] = ledger.take_back(A).replacements
    ledger.mark_failed(middle)
    [new] = ledger.take_back(B).replacements
    with pytest.raises(Denied):
        ledger.mark_failed(middle)
    ledger.render(new, draw)
    ledger.mark_failed(new)
    assert ledger.accounting(B, ledger.revision)["F"] == 1
    assert ledger.release_state(old) == "not rebuilt"


def test_recipe_is_immutable_and_pinned_before_any_consent(ledger, tmp_path):
    recipe = '{"template":"clean"}'
    assert ledger.pinned_recipe("card", A) is None
    ledger.pin_recipe("card", A, recipe)
    with pytest.raises(Denied):
        ledger.pin_recipe("card", A, "{}")
    ledger.grant(A)
    with closing(Ledger(tmp_path / "work.sqlite")) as reader:
        assert reader.pinned_recipe("card", A) == recipe
        assert reader.pinned_recipe("card", B) is None
        changes = reader.db.total_changes
        reader.pin_recipe("card", A, recipe)
        assert reader.db.total_changes == changes
        with pytest.raises(Denied):
            reader.pin_recipe("card", A, "{}")
        with pytest.raises(Denied):
            reader.pin_recipe("late", A, recipe)
    ledger.take_back(A)
    with pytest.raises(Denied):
        ledger.pin_recipe("late", A, recipe)


def test_recheck_staged_replacement_only(ledger):
    original = ready(ledger, [])
    with pytest.raises(Denied):
        ledger.check_staged(original, "deliver", pytest.fail)
    _, new, fence = replacement(ledger)
    with pytest.raises(Denied, match="encoding"):
        ledger.check_staged(new, "deliver", lambda _: b"other")
    digest = ledger.check_staged(new, "deliver", lambda data: data)
    assert digest == sha256(draw([])).hexdigest()
    ledger.send(new, fence, host_checked_digest=digest)
    with pytest.raises(Denied):
        ledger.check_staged(new, "sent", pytest.fail)
