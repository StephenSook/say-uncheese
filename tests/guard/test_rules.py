from contextlib import closing
from dataclasses import asdict

import pytest
from hypothesis import given
from hypothesis import strategies as st

from services.guard.ledger_adapter import Rule
from services.ledger import Ledger, withdrawn_rules

ENDPOINT = dict(host="photos.invalid", port=443, method="GET", path="/photo")


def test_default_and_null_binary_share_one_withdrawal(state):
    with closing(Ledger(state)) as ledger:
        asset = "a" * 64
        ledger.grant(asset)
        rev = ledger.take_back(asset, rule=ENDPOINT).revision
        assert ledger.take_back(asset, rule=dict(ENDPOINT, binary=None)).revision == rev
        assert ledger.list_withdrawn() == [
            dict(ENDPOINT, binary=None, asset_id=asset, withdrawal_revision=rev)
        ]


@pytest.mark.parametrize("path", ["", "viewer", "/", "/a//b", "/a/../b", "/bin/*", "/a?", "/[a]"])
def test_invalid_binary_rejected_by_both(path):
    row = dict(ENDPOINT, binary=path)
    with pytest.raises(ValueError, match="binary"):
        withdrawn_rules.validate(rule=row)
    with pytest.raises(ValueError, match="binary"):
        Rule(**row)


scalar = st.none() | st.booleans() | st.integers() | st.text()
rows = st.fixed_dictionaries(
    {field: st.just(value) | scalar for field, value in ENDPOINT.items()},
    optional={"binary": st.just("/bin/viewer") | scalar, "extra": scalar},
) | st.dictionaries(st.sampled_from(list(ENDPOINT)), scalar)


@given(rows)
def test_ledger_and_guard_accept_exactly_the_same_rows(row):
    try:
        (validated,) = withdrawn_rules.validate(rule=row)
    except ValueError:
        with pytest.raises((TypeError, ValueError)):
            Rule(**row)
    else:
        assert asdict(Rule(**row)) == validated


@pytest.mark.parametrize("host", ["BÜCHER.example.", "photos.invalid."])
def test_literal_dns_names_round_trip(host):
    row = dict(ENDPOINT, host=host, binary=None)
    assert withdrawn_rules.validate(rule=row) == [asdict(Rule(**row))]


@pytest.mark.parametrize("path", ["/a//b", "/a%2Fb"])
def test_ambiguous_withdrawal_paths_fail_before_writing(path):
    with pytest.raises(ValueError, match="path"):
        withdrawn_rules.validate(rule=dict(ENDPOINT, path=path))


def test_low_level_insert_checks_entire_batch(state):
    with closing(Ledger(state)) as ledger:
        with pytest.raises(ValueError, match="binary"):
            withdrawn_rules.add(
                ledger.db,
                "a" * 64,
                1,
                [dict(ENDPOINT, binary="/bin/view"), dict(ENDPOINT, binary="*")],
            )
        assert ledger.list_withdrawn() == []
