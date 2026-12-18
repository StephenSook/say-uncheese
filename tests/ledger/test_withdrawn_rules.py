import sqlite3
from contextlib import closing

import pytest

from services.ledger import Denied, Ledger
from tests.ledger.helpers import A, B, ready

RULE = dict(host="photos.invalid", port=443, method="GET", path="/photo", binary="/bin/card")


@pytest.fixture
def ledger(tmp_path):
    with closing(Ledger(tmp_path / "work.sqlite")) as workshop:
        workshop.grant(A)
        yield workshop


def test_restore_rises_and_removes_only_its_own_rules(ledger, tmp_path):
    start = ledger.grant(B)
    first = ledger.take_back(A, rule=RULE).revision
    second = ledger.take_back(B, rule=RULE).revision
    with closing(Ledger(tmp_path / "work.sqlite")) as reader:
        assert reader.list_withdrawn() == [
            dict(RULE, asset_id=A, withdrawal_revision=first),
            dict(RULE, asset_id=B, withdrawal_revision=second),
        ]
        restored = ledger.restore(A, first)
        assert start < first < second < restored == reader.revision
        assert reader.list_withdrawn() == [dict(RULE, asset_id=B, withdrawal_revision=second)]
        later = ledger.take_back(A, rule=RULE).revision
        with pytest.raises(Denied):
            ledger.restore(A, first)
        assert reader.revision == later > restored
        assert len(reader.list_withdrawn()) == 2
        prior = ledger.restore(B, second)
        assert later < prior < ledger.restore(A, later) == reader.revision
        assert reader.list_withdrawn() == []


def test_multiple_paths_and_retries(ledger):
    thumbnail = dict(RULE, path="/thumbnail")
    result = ledger.take_back(A, rules=[RULE, thumbnail, RULE])
    again = ledger.take_back(A, rule=RULE)
    assert again.revision == result.revision
    assert again.superseded == again.replacements == []
    assert ledger.list_withdrawn() == [
        dict(rule, asset_id=A, withdrawal_revision=result.revision) for rule in (RULE, thumbnail)
    ]


def test_rule_failure_rolls_back_withdrawal(ledger):
    old = ready(ledger)
    before = ledger.revision
    ledger.db.execute("""
        CREATE TEMP TRIGGER refuse_rule AFTER INSERT ON withdrawn_rules
        BEGIN SELECT RAISE(ABORT,'rule refused'); END
    """)
    with pytest.raises(sqlite3.IntegrityError, match="rule refused"):
        ledger.take_back(A, rule=RULE)
    assert ledger.revision == before
    assert ledger.list_withdrawn() == []
    assert ledger.card_state(old) == "has_picture"
    assert ledger.take_back(A).superseded == [old]


def test_restore_failure_keeps_withdrawal(ledger):
    rev = ledger.take_back(A, rule=RULE).revision
    ledger.db.execute("""
        CREATE TEMP TRIGGER refuse_restore AFTER DELETE ON withdrawn_rules
        BEGIN SELECT RAISE(ABORT,'restore refused'); END
    """)
    with pytest.raises(sqlite3.IntegrityError, match="restore refused"):
        ledger.restore(A, rev)
    assert ledger.list_withdrawn() == [dict(RULE, asset_id=A, withdrawal_revision=rev)]
    assert ledger.revision == rev
    with pytest.raises(Denied):
        ready(ledger)
