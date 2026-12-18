"""Exercise the workshop boundary without starting any external services."""

import json
from pathlib import Path

import pytest

from services.broker.helpers import Decision
from tests.broker.test_helpers import FakeIntake, FakeProfile, job, reply, runner


class NoLedger:
    def __getattr__(self, name):
        raise AssertionError(f"Unexpected ledger use: {name}")


@pytest.mark.parametrize(
    "store,error",
    [
        ({}, None),
        ({"photo": None}, "the card was made without the picture"),
        ({"photo": "ab" * 32}, "the card holds a different picture than this job's"),
        ({"digest": "cd" * 32}, "intake card bytes do not match the intake digest"),
    ],
)
def test_service_owns_version_and_render(tmp_path, store, error):
    intake = FakeIntake(tmp_path)

    def turn():
        intake.store(**store)
        return reply("CARD_READY")

    helper = runner(tmp_path, NoLedger(), FakeProfile(turn), intake)
    default = helper.decide
    result = helper.make_card(
        job(), version=17, render=False, decide=lambda draft: Decision(False, "test-fixture:no")
    )
    assert result.ledger_version == 17 and not result.ledger_digest_matches
    assert result.card_bytes == (None if error else b"card png")
    assert result.errors == ([error] if error else [])
    assert not result.approved and helper.decide is default
    assert "card png" not in repr(result)
    summary = json.loads((Path(result.attempt) / "summary.json").read_bytes())
    assert summary["ledger_version"] == 17 and "card_bytes" not in summary
