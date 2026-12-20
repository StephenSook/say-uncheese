from contextlib import closing
from hashlib import sha256

import pytest

from services.ledger.ledger import Denied, Ledger
from tests.ledger.helpers import A, B, draw, legacy_send, ready, rows, verify_draw


@pytest.fixture
def ledger(tmp_path):
    with closing(Ledger(tmp_path / "work.sqlite", verify_release=verify_draw)) as workshop:
        workshop.pin_recipe("same", A, '{"template":"clean"}')
        workshop.pin_recipe("family", B, '{"template":"clean"}')
        workshop.grant(A)
        yield workshop


def release(ledger, version, *, legacy=False):
    ledger.render(version, draw)
    ledger.collect(version)
    if legacy:
        legacy_send(ledger, version)
    else:
        fence = ledger.authorize(version, ledger.revision)
        ledger.send(version, fence)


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
    for version in (failed, unchecked):
        release(ledger, version, legacy=True)
    before = ledger.accounting(A, rev)
    assert before["N"] == before["pending"] == len(pairs)
    assert before["K"] == before["F"] == before["failed"] == 0
    release(ledger, passed)
    ledger.record_release_check(failed, passed=False)
    with closing(Ledger(tmp_path / "work.sqlite")) as reader:
        report = reader.accounting(asset_id=A, withdrawal_revision=rev)
        assert report["N"] == len(pairs)
        assert report["K"] == 1
        assert report["F"] == report["failed"] == report["pending"] == 1
        assert report["K"] + report["F"] + report["pending"] + report["unverified"] == report["N"]
        assert report["D"] == 0
        assert report["rows"] == [
            dict(
                withdrawal_revision=rev,
                old_version_id=old,
                replacement_version_id=new,
                sent_revision=rev,
                release_check=check,
                status=status,
            )
            for (old, new), check, status in zip(
                pairs, [True, False, None], ["passed", "failed", "pending"], strict=True
            )
        ]
        assert report["rows"][-1]["replacement_version_id"] == unchecked


def test_check_requires_a_release_and_cannot_be_rewritten(ledger):
    ready(ledger)
    [new] = ledger.take_back(A).replacements
    with pytest.raises(Denied):
        ledger.record_release_check(new, False)
    release(ledger, new, legacy=True)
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
    assert ledger.accounting(A, rev) == dict(
        N=0,
        K=0,
        F=0,
        failed=0,
        pending=0,
        unverified=0,
        rows=[],
        S=0,
        S_rows=[],
        D=0,
        U=0,
        U_changed=0,
        U_unknown=0,
        U_candidates=[],
        U_rows=[],
    )


def test_already_sent_is_separate_and_stable_after_restore(ledger):
    sent = ready(ledger)
    original = ledger.revision
    ledger.send(sent, ledger.authorize(sent, original))
    other = ready(ledger, [])
    ledger.send(other, ledger.authorize(other, original))
    rev = ledger.take_back(A).revision
    restored = ledger.restore(A, rev)
    fresh = ready(ledger)
    ledger.send(fresh, ledger.authorize(fresh, restored))
    report = ledger.accounting(A, rev)
    assert report["S"] == 1
    assert report["S_rows"] == [dict(version_id=sent, sent_revision=original)]
    assert report["N"] == report["K"] == report["F"] == report["pending"] == 0
    assert report["D"] == 0
    assert report["U_candidates"] == [other]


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
    assert ledger.accounting(A, rev)["U_changed"] == 1


def test_each_item_without_a_picture_is_compared_against_its_saved_digest(ledger, tmp_path):
    other_item = ready(ledger, [], card="unrelated")
    same = ready(ledger, [])
    changed = ready(ledger, [])
    missing = ledger.queue("family", [], ledger.revision)
    ready(ledger)
    ready(ledger)
    rev = ledger.take_back(A).revision
    ledger.render(missing, draw)
    ledger.db.execute("UPDATE versions SET digest=NULL WHERE id=?", (changed,))
    ready(ledger, [])
    ledger.take_back(A)
    with closing(Ledger(tmp_path / "work.sqlite")) as other:
        report = other.accounting(A, rev)
    digest = sha256(draw([])).hexdigest()
    assert report["U_candidates"] == [other_item, same]
    assert (report["U"], report["U_changed"], report["U_unknown"]) == (2, 1, 1)
    row = dict(snapshot_digest=digest, current_digest=digest, status="unchanged")
    assert report["U_rows"] == [
        dict(version_id=other_item, **row),
        dict(version_id=same, snapshot_digest=digest, current_digest=digest, status="unchanged"),
        dict(version_id=changed, snapshot_digest=digest, current_digest=None, status="changed"),
        dict(version_id=missing, snapshot_digest=None, current_digest=digest, status="unknown"),
    ]


def test_injected_late_send_tripwire_excludes_fresh_grants(ledger):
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


def test_injected_same_revision_send_tripwire(ledger):
    old = ready(ledger)
    fence = ledger.authorize(old, ledger.revision)
    rev = ledger.take_back(A).revision
    with pytest.raises(Denied):
        ledger.send(old, fence)
    with pytest.raises(Denied):
        ledger.authorize(old, rev)
    assert ledger.accounting(A, rev)["D"] == 0
    # Only a direct event insert can bypass the public release checks.
    ledger.db.execute("INSERT INTO events(kind,version,revision) VALUES('send',?,?)", (old, rev))
    report = ledger.accounting(A, rev)
    assert report["D"] == 1
    assert report["S"] == 0


def test_missing_replacement_cannot_balance_superseded_count(ledger):
    ready(ledger)
    [new] = ledger.take_back(A).replacements
    ledger.db.execute(
        "UPDATE versions SET replaces=NULL, withdrawal_revision=NULL WHERE id=?", (new,)
    )
    with pytest.raises(RuntimeError, match="accounting"):
        ledger.accounting(A, ledger.revision)


@pytest.mark.parametrize("raises", [True, False])
def test_failed_build_survives_reopen_until_successful_retry(ledger, tmp_path, raises):
    ready(ledger)
    [new] = ledger.take_back(A).replacements
    rev = ledger.revision

    def cannot_build(_):
        if raises:
            raise RuntimeError("renderer stopped")
        return b""

    with pytest.raises(RuntimeError if raises else ValueError):
        ledger.render(new, cannot_build)
    with closing(Ledger(tmp_path / "work.sqlite")) as reader:
        report = reader.accounting(A, rev)
        assert report["N"] == report["failed"] == report["F"] == 1
        assert report["pending"] == report["K"] == 0
        assert report["rows"][0]["status"] == "failed"
    ledger.render(new, draw)
    report = ledger.accounting(A, rev)
    assert report["pending"] == 1
    assert report["F"] == report["failed"] == report["K"] == 0


def test_cascade_keeps_each_withdrawal_separate(ledger):
    ledger.grant(B)
    old = ready(ledger, [A, B])
    first = ledger.take_back(A)
    second = ledger.take_back(B)
    [last] = second.replacements
    release(ledger, last)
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
    assert report["N"] == report["pending"] == 1
    assert report["F"] == report["failed"] == report["K"] == 0
    assert report["D"] == 0


def test_legacy_withdrawal_uses_only_saved_same_card_evidence(ledger, tmp_path):
    same = ready(ledger, [])
    ready(ledger, [], card="unrelated")
    missing = ledger.queue("family", [], ledger.revision)
    ready(ledger)
    rev = ledger.take_back(A).revision
    # The old ledger kept every known digest, without card scope or missing values.
    ledger.db.execute(
        """CREATE TABLE unchanged_versions AS
           SELECT ? AS withdrawal_revision,id AS version_id,digest FROM versions
           WHERE digest IS NOT NULL AND NOT EXISTS (
               SELECT 1 FROM dependencies WHERE version=versions.id
           )""",
        (rev,),
    )
    ledger.db.execute("DROP TABLE withdrawal_snapshots")
    ledger.render(missing, draw)
    ready(ledger, [])
    with closing(Ledger(tmp_path / "work.sqlite")) as reader:
        report = reader.accounting(A, rev)
    assert report["U_candidates"] == [same]
    assert [row["version_id"] for row in report["U_rows"]] == [same, missing]
    assert report["U_unknown"] == 1
