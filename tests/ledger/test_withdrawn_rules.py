import sqlite3
from contextlib import closing

import pytest

from services.ledger import Denied, Ledger
from tests.ledger.helpers import A, B, ready, rows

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
    ledger.db.execute("DROP TRIGGER refuse_rule")
    result = ledger.take_back(A, rule=RULE)
    assert result.superseded == [old]
    assert ledger.list_withdrawn() == [dict(RULE, asset_id=A, withdrawal_revision=result.revision)]
    assert rows(ledger, "SELECT version, revision FROM events WHERE kind='supersede'") == [
        (old, result.revision)
    ]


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


def test_retry_adds_new_path_under_original_revision(ledger):
    rev = ledger.take_back(A, rule=RULE).revision
    ledger.grant(B)
    other = dict(RULE, path="/thumbnail")
    for rule in (other, RULE):
        result = ledger.take_back(A, rule=rule)
        assert result.revision == rev
        assert result.superseded == result.replacements == []
        assert ledger.list_withdrawn() == [
            dict(item, asset_id=A, withdrawal_revision=rev) for item in (RULE, other)
        ]


def test_retry_rolls_back_all_new_paths_together(ledger):
    rev = ledger.take_back(A, rule=RULE).revision
    ledger.db.execute("""
        CREATE TEMP TRIGGER refuse_last AFTER INSERT ON withdrawn_rules
        WHEN NEW.path='/last' BEGIN SELECT RAISE(ABORT,'rule refused'); END
    """)
    with pytest.raises(sqlite3.IntegrityError, match="rule refused"):
        ledger.take_back(A, rules=[dict(RULE, path=p) for p in ("/next", "/last")])
    assert ledger.list_withdrawn() == [dict(RULE, asset_id=A, withdrawal_revision=rev)]


@pytest.mark.parametrize(
    "args,field",
    [
        (dict(rule=RULE, rules=[RULE]), "rules"),
        (dict(rule=RULE, rules=[]), "rules"),
        (dict(rules="photo"), "rules"),
        (dict(rules=42), "rules"),
        (dict(rules=[RULE, "photo"]), "rules"),
        (dict(rule=[RULE]), "rule"),
        # A missing binary is valid: the withdrawal covers every binary.
        *[
            (dict(rule={k: v for k, v in RULE.items() if k != key}), key)
            for key in RULE
            if key != "binary"
        ],
        (dict(rule=dict(RULE, host=1)), "host"),
        (dict(rule=dict(RULE, host="*.invalid")), "host"),
        (dict(rule=dict(RULE, host="https://photos.invalid")), "host"),
        (dict(rule=dict(RULE, host="photos..invalid")), "host"),
        (dict(rule=dict(RULE, port=True)), "port"),
        (dict(rule=dict(RULE, port="443")), "port"),
        (dict(rule=dict(RULE, port=0)), "port"),
        (dict(rule=dict(RULE, port=65536)), "port"),
        (dict(rule=dict(RULE, method="POST")), "method"),
        (dict(rule=dict(RULE, path=1)), "path"),
        (dict(rule=dict(RULE, path="photo")), "path"),
        (dict(rule=dict(RULE, path="/photos/*")), "path"),
        (dict(rule=dict(RULE, path="/photo?id=4")), "path"),
        (dict(rule=dict(RULE, path="/photo/{id}")), "path"),
        (dict(rule=dict(RULE, binary=False)), "binary"),
        (dict(rules=[RULE, dict(RULE, binary=" ")]), "binary"),
        (dict(rule=dict(RULE, binary="python3")), "binary"),
        (dict(rule=dict(RULE, binary="/usr/bin/../bin/python3")), "binary"),
        (dict(rule=dict(RULE, path="/%2e%2e/photo")), "path"),
        (dict(rule=dict(RULE, path="/a//photo")), "path"),
    ],
)
def test_invalid_rule_refused_before_write(ledger, args, field):
    changes = ledger.db.total_changes
    with pytest.raises(ValueError, match=field):
        ledger.take_back(A, **args)
    assert ledger.db.total_changes == changes


def test_missing_binary_withdraws_every_binary(ledger):
    rule = {k: v for k, v in RULE.items() if k != "binary"}
    rev = ledger.take_back(A, rule=rule).revision
    rows = ledger.list_withdrawn()
    assert len(rows) == 1 and rows[0]["withdrawal_revision"] == rev
    assert rows[0]["binary"] in (None, "")


def test_host_is_stored_in_lowercase_ascii(ledger):
    ledger.take_back(A, rule=dict(RULE, host=RULE["host"].upper()))
    assert ledger.list_withdrawn()[0]["host"] == RULE["host"].lower()
