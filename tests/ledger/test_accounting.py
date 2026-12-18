from contextlib import closing

import pytest

from services.ledger.ledger import Denied, Ledger
from tests.ledger.helpers import A, B, draw, ready, rows


@pytest.fixture
def ledger(tmp_path):
    with closing(Ledger(tmp_path / "work.sqlite")) as workshop:
        workshop.grant(A)
        yield workshop


def release(ledger, version):
    ledger.render(version, draw)
    ledger.collect(version)
    ledger.send(version, ledger.authorize(version, ledger.revision))


def test_persisted_pairs_and_checked_releases(ledger, tmp_path):
    sent = ready(ledger)
    ledger.send(sent, ledger.authorize(sent, ledger.revision))
    queued = ledger.queue("same", [A, A], ledger.revision)
    rendered = ledger.queue("same", [A], ledger.revision)
    ledger.render(rendered, draw)
    collected = ready(ledger)
    result = ledger.take_back(A)
    rev = result.revision
    pairs = list(zip([queued, rendered, collected], result.replacements, strict=True))
    assert rows(ledger, "SELECT * FROM withdrawal_versions ORDER BY old_version_id") == [
        (rev, old, new) for old, new in pairs
    ]
    passed, failed, unchecked = result.replacements
    for version in result.replacements:
        release(ledger, version)
    before = ledger.accounting(A, rev)
    assert (before["N"], before["K"], before["F"]) == (len(pairs), 0, len(pairs))
    ledger.record_release_check(passed, passed=True)
    ledger.record_release_check(failed, passed=False)
    with closing(Ledger(tmp_path / "work.sqlite")) as reader:
        report = reader.accounting(asset_id=A, withdrawal_revision=rev)
        assert report["N"] == len(pairs)
        assert report["K"] == 1
        assert report["F"] == report["N"] - report["K"]
        assert report["D"] == 0
        assert report["rows"] == [
            dict(
                withdrawal_revision=rev,
                old_version_id=old,
                replacement_version_id=new,
                sent_revision=rev,
                release_check=check,
            )
            for (old, new), check in zip(pairs, [True, False, None], strict=True)
        ]
        assert report["rows"][-1]["replacement_version_id"] == unchecked


def test_check_requires_a_release_and_cannot_be_rewritten(ledger):
    ready(ledger)
    [new] = ledger.take_back(A).replacements
    with pytest.raises(Denied):
        ledger.record_release_check(new, True)
    release(ledger, new)
    with pytest.raises(ValueError):
        ledger.record_release_check(new, "false")
    ledger.record_release_check(new, False)
    ledger.record_release_check(new, False)
    with pytest.raises(Denied):
        ledger.record_release_check(new, True)
    assert ledger.accounting(A, ledger.revision)["K"] == 0


def test_unknown_is_distinct_from_no_affected_versions(ledger):
    rev = ledger.take_back(A).revision
    with pytest.raises(Denied):
        ledger.accounting(B, rev)
    with pytest.raises(Denied):
        ledger.accounting(A, rev - 1)
    assert ledger.accounting(A, rev) == dict(N=0, K=0, F=0, D=0, U_candidates=[], rows=[])


def test_digest_comparison_uses_both_sides_of_withdrawal(ledger):
    unchanged = ready(ledger, [])
    changed = ready(ledger, [])
    missing = ledger.queue("no digest", [], ledger.revision)
    ready(ledger)
    ledger.db.execute(f"""
        CREATE TEMP TRIGGER change_digest AFTER INSERT ON events WHEN NEW.kind='withdraw'
        BEGIN UPDATE versions SET digest='changed' WHERE id={changed}; END
    """)
    rev = ledger.take_back(A).revision
    ledger.render(missing, draw)
    ready(ledger, [])
    assert ledger.accounting(A, rev)["U_candidates"] == [unchanged]


def test_late_send_counter_uses_events_and_excludes_fresh_grants(ledger):
    old = ready(ledger)
    rev = ledger.take_back(A).revision
    restored = ledger.restore(A, rev)
    fresh = ready(ledger)
    ledger.send(fresh, ledger.authorize(fresh, restored))
    assert ledger.accounting(A, rev)["D"] == 0
    # Positive control. Inject a late release without changing the old job state.
    ledger.db.execute(
        "INSERT INTO events(kind,version,revision) VALUES('send',?,?)", (old, restored)
    )
    assert ledger.accounting(A, rev)["D"] == 1


def test_cascade_keeps_each_withdrawal_separate(ledger):
    ledger.grant(B)
    old = ready(ledger, [A, B])
    first = ledger.take_back(A)
    second = ledger.take_back(B)
    [last] = second.replacements
    release(ledger, last)
    ledger.record_release_check(last, True)
    assert ledger.card_state(old) == "rebuilt"
    assert ledger.accounting(A, first.revision)["F"] == 1
    assert ledger.accounting(B, second.revision)["K"] == 1


def test_withdraw_while_rendering_counts_the_job(ledger, tmp_path):
    old = ledger.queue("card", [A], ledger.revision)

    def interrupt(inputs):
        with closing(Ledger(tmp_path / "work.sqlite")) as other:
            assert other.take_back(A).superseded == [old]
        return draw(inputs)

    with pytest.raises(Denied):
        ledger.render(old, interrupt)
    report = ledger.accounting(A, ledger.revision)
    assert report["N"] == report["F"] == 1
    assert report["D"] == 0
