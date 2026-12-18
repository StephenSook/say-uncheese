"""Use separate workshop connections to control commit order."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest

from services.broker.delivery import card_state, deliver, releases
from services.broker.rebuild import prepare_card, rebuild_after
from services.ledger import Denied, Ledger
from tests.ledger.helpers import A, draw, legacy_send, ready, rows


@pytest.fixture
def ledger(tmp_path):
    with closing(Ledger(tmp_path / "work.sqlite")) as db:
        prepare_card(db, "family", A, "globe-v1")
        db.grant(A)
        yield db


def test_delivery_includes_direct_ledger_sends(ledger):
    direct, via_broker = ready(ledger), ready(ledger)
    ledger.send(direct, ledger.authorize(direct, ledger.revision))
    api = Mock(spec_set=Ledger, wraps=ledger)
    assert deliver(api, via_broker, ledger.revision, {"label": "mock"}) == draw([A])
    assert [r.version_id for r in releases(api)] == [direct, via_broker]
    assert card_state(api, direct) == "already sent"


def test_legacy_send_without_a_timestamp_stays_in_release_order(ledger):
    recent, legacy = ready(ledger), ready(ledger)
    rev = ledger.revision
    ledger.send(legacy, ledger.authorize(legacy, rev))
    ledger.db.execute("DELETE FROM releases")
    ledger.send(recent, ledger.authorize(recent, rev))

    assert ledger.releases()[0] == (legacy, rev, None)
    first, second = releases(ledger)
    assert (first.version_id, first.fence_revision, first.released_at) == (legacy, rev, None)
    assert second.version_id == recent
    assert second.released_at.tzinfo == UTC


@pytest.mark.parametrize("first", ["withdraw", "send"])
def test_commit_order(ledger, tmp_path, monkeypatch, first):
    old = ready(ledger)
    revision = ledger.revision
    authorize = ledger.authorize
    recipient = {"label": "mock"}
    with closing(Ledger(tmp_path / "work.sqlite")) as owner:
        if first == "withdraw":

            def race(version, expected_revision):
                fence = authorize(version, expected_revision)
                assert owner.take_back(A).superseded == [old]
                return fence

            monkeypatch.setattr(ledger, "authorize", race)
            with pytest.raises(Denied, match="Stale revision"):
                deliver(ledger, old, revision, recipient)
            assert card_state(owner, old) == "not rebuilt"
            assert releases(owner) == []
            assert owner.sent_versions(A) == []
        else:
            assert deliver(ledger, old, revision, recipient) == draw([A])
            assert owner.take_back(A).superseded == []
            assert card_state(owner, old) == "already sent"
            assert owner.sent_versions(A) == [old]
            assert [r.version_id for r in releases(owner)] == [old]
        report = owner.accounting(A, owner.revision)
        assert report["D"] == 0
        assert report["N"] == (first == "withdraw")
        assert report["S"] == (first == "send")


def test_late_commit_tripwire_with_fault_injected_ledger(ledger, tmp_path, monkeypatch):
    old = ready(ledger)
    revision = ledger.revision
    authorize = ledger.authorize
    with closing(Ledger(tmp_path / "work.sqlite")) as owner:

        def faulty_authorize(version, expected_revision):
            fence = authorize(version, expected_revision)
            # Simulate a broken send that trusts its pre-withdrawal snapshot.
            saved = ledger._check(version, "deliver")
            assert owner.take_back(A).superseded == [old]
            assert owner.accounting(A, owner.revision)["D"] == 0
            monkeypatch.setattr(ledger, "_expect", lambda rev: None)
            monkeypatch.setattr(ledger, "_check", lambda version, stage: saved)
            return fence

        monkeypatch.setattr(ledger, "authorize", faulty_authorize)
        assert deliver(ledger, old, revision, {"label": "fictional"}) == draw([A])
        assert owner.accounting(A, owner.revision)["D"] == 1
        assert [r.version_id for r in releases(owner)] == [old]
        assert rows(
            owner, "SELECT kind FROM events WHERE kind IN ('withdraw','send') ORDER BY seq"
        ) == [("withdraw",), ("send",)]


@pytest.mark.parametrize("recipient", [None, "mock", {}, {"label": "real"}, {"label": ["mock"]}])
def test_require_label_before_authorizing(ledger, recipient):
    old = ready(ledger)
    with pytest.raises(ValueError, match="label"):
        deliver(ledger, old, ledger.revision, recipient)
    assert rows(ledger, "SELECT version FROM jobs") == [(old,)]
    assert not rows(ledger, "SELECT version FROM events WHERE kind IN ('authorize','send')")


def test_public_send_cannot_skip_rebuild_checks(ledger):
    old = ready(ledger)
    [new] = ledger.take_back(A).replacements
    ledger.render(new, draw)
    ledger.collect(new)
    assert ledger.card_state(old) == "rebuilt"
    assert card_state(ledger, old) == "not rebuilt"
    with pytest.raises(Denied):
        deliver(ledger, new, ledger.revision, {"label": "mock"})
    assert not rows(ledger, "SELECT version FROM events WHERE kind IN ('authorize','send')")
    assert releases(ledger) == []
    assert rebuild_after(ledger, A, ledger.revision).F == 1
    assert card_state(ledger, old) == "not rebuilt"


def test_unchecked_or_failed_send_is_not_rebuilt(ledger):
    old = ready(ledger)
    [new] = ledger.take_back(A).replacements
    ledger.render(new, draw)
    ledger.collect(new)
    legacy_send(ledger, new)
    assert card_state(ledger, old) == card_state(ledger, new) == "not rebuilt"
    ledger.record_release_check(new, False)
    assert card_state(ledger, old) == card_state(ledger, new) == "not rebuilt"


def test_evidence_survives_reopen_and_retry(ledger, tmp_path):
    sent, old = ready(ledger), ready(ledger)
    before = ledger.revision
    start = datetime.now(UTC)
    deliver(ledger, sent, before, {"label": "fictional"})
    batch = ledger.take_back(A)
    [new] = batch.replacements
    assert rebuild_after(ledger, A, batch.revision).K == 1
    end = datetime.now(UTC)
    with closing(Ledger(tmp_path / "work.sqlite")) as reader:
        assert card_state(reader, sent) == "already sent"
        assert card_state(reader, old) == card_state(reader, new) == "rebuilt"
        with pytest.raises(Denied):
            deliver(reader, sent, reader.revision, {"label": "mock"})
        assert rebuild_after(reader, A, batch.revision).K == 1
        evidence = releases(reader)
    assert [(r.version_id, r.fence_revision) for r in evidence] == [
        (sent, before),
        (new, batch.revision),
    ]
    for r in evidence:
        assert int(start.timestamp() * 1000) <= int(r.released_at.timestamp() * 1000)
        assert r.released_at <= end
        assert r.released_at.tzinfo == UTC


def test_evidence_failure_rolls_back_send(ledger):
    old = ready(ledger)
    ledger.db.execute("""
        CREATE TEMP TRIGGER interrupt BEFORE INSERT ON releases
        BEGIN SELECT RAISE(ABORT,'evidence failed'); END
    """)
    with pytest.raises(sqlite3.IntegrityError, match="evidence failed"):
        deliver(ledger, old, ledger.revision, {"label": "mock"})
    assert releases(ledger) == []
    assert ledger.sent_versions(A) == []
    ledger.db.execute("DROP TRIGGER interrupt")
    assert deliver(ledger, old, ledger.revision, {"label": "mock"}) == draw([A])
    assert [r.version_id for r in releases(ledger)] == [old]


def test_unrelated_or_unknown_has_no_withdrawal_state(ledger):
    for version in (ready(ledger, []), ready(ledger), -1):
        with pytest.raises(Denied):
            card_state(ledger, version)
