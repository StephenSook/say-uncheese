from contextlib import closing

import pytest

from services.ledger.ledger import Denied, Ledger
from tests.ledger.helpers import A, B, draw, ready, rows, verify_draw


@pytest.fixture
def ledger(tmp_path):
    with closing(Ledger(tmp_path / "work.sqlite", verify_release=verify_draw)) as workshop:
        workshop.pin_recipe("family", A, '{"template":"clean"}')
        workshop.grant(A)
        yield workshop


def test_private_workshops(tmp_path, ledger):
    assert (tmp_path / "work.sqlite").stat().st_mode & 0o077 == 0
    assert rows(ledger, "PRAGMA synchronous") == [(2,)]  # FULL
    with closing(Ledger(tmp_path / "other.sqlite")) as other:
        assert other.revision == 0
        with pytest.raises(Denied):
            other.queue("card", [A], other.revision)


def test_take_back_pairs_every_stage_once(ledger):
    rev = ledger.grant(asset_id=B)
    queued = ledger.queue("same", [A, B, A], rev)
    rendered = ledger.queue("same", [A], rev)
    ledger.render(rendered, draw)
    collected = ready(ledger)
    sent = ready(ledger)
    candidate = "SELECT state,candidate FROM versions WHERE id=?"
    assert rows(ledger, candidate, rendered) == [("collect", draw([A]))]
    assert rows(ledger, candidate, sent) == [("deliver", draw([A]))]
    ledger.send(sent, ledger.authorize(sent, rev))
    assert rows(ledger, candidate, sent) == [("sent", None)]
    result = ledger.take_back(asset_id=A)
    assert rows(ledger, candidate, rendered) == [("superseded", None)]
    assert rows(ledger, candidate, collected) == [("superseded", None)]
    assert result.revision == rev + 1
    assert result.superseded == [queued, rendered, collected]
    assert result.replacements == [job.version for job in ledger.pending()]
    assert [job.replaces for job in ledger.pending()] == result.superseded
    assert [ledger.manifest(v) for v in result.replacements] == [(B,), (), ()]
    assert ledger.sent_versions(asset_id=A) == [sent]
    again = ledger.take_back(A)
    assert again.revision == result.revision
    assert again.superseded == again.replacements == []
    ledger.restore(asset_id=A, withdrawal_revision=result.revision)
    with pytest.raises(Denied):
        ledger.restore(A, result.revision)


def test_fence_bound_to_version_and_release_visible_on_return(ledger, tmp_path):
    first, second = ready(ledger), ready(ledger)
    rev = ledger.revision
    fence = ledger.authorize(version_id=first, expected_revision=rev)
    assert (fence.version_id, fence.revision) == (first, rev)
    ledger.authorize(second, rev)
    with pytest.raises(Denied):
        ledger.send(second, fence)
    with closing(Ledger(tmp_path / "work.sqlite")) as reader:
        assert reader.sent_versions(A) == []
        assert ledger.send(version_id=first, fence=fence) == draw([A])
        assert reader.sent_versions(A) == [first]
        assert rows(reader, "SELECT version,revision FROM events WHERE kind='send'") == [
            (first, rev)
        ]
        with pytest.raises(Denied):
            reader.send(first, fence)


def test_card_states_follow_rebuild_and_keep_prior_releases(ledger):
    old = ready(ledger)
    sent = ready(ledger)
    free = ready(ledger, [])
    ledger.send(sent, ledger.authorize(sent, ledger.revision))
    assert ledger.card_state(version_id=old) == "has_picture"
    assert ledger.card_state(-1) == "unknown"
    assert ledger.card_state(free) == "untouched"
    [new] = ledger.take_back(A).replacements
    assert ledger.card_state(sent) == "already_sent"
    assert ledger.card_state(old) == ledger.card_state(new) == "not_rebuilt_yet"
    assert ledger.card_state(free) == "untouched"
    ledger.render(new, draw)
    assert ledger.card_state(old) == ledger.card_state(new) == "rebuilt"
    ledger.collect(new)
    fence = ledger.authorize(new, ledger.revision)
    ledger.send(new, fence)
    assert ledger.card_state(old) == "rebuilt"
    assert ledger.card_state(new) == "already_sent"


def test_unknown_manifest_is_not_a_picture_free_card(ledger):
    free = ready(ledger, [])
    assert ledger.manifest(free) == ()
    with pytest.raises(Denied):
        ledger.manifest(-1)


def test_unknown_photo_is_not_a_known_photo_with_no_releases(ledger):
    assert ledger.sent_versions(A) == []
    with pytest.raises(Denied):
        ledger.sent_versions(B)


def test_invalid_id_cannot_report_a_clean_card(ledger):
    free = ready(ledger, [])
    assert ledger.card_state(free) == "untouched"
    assert ledger.card_state(str(free)) == "unknown"


def test_refuse_shared_database_before_writing(tmp_path):
    path = tmp_path / "shared.sqlite"
    path.touch()
    path.chmod(0o644)
    with pytest.raises(PermissionError), closing(Ledger(path)):
        pass
    assert not path.read_bytes()


@pytest.mark.parametrize("bad", [True, "1", 1.0])
@pytest.mark.parametrize(
    "operation", ["authorize", "send", "collect", "render", "manifest", "record_release_check"]
)
def test_version_id_must_be_plain_int_before_write(ledger, operation, bad):
    version = ledger.queue("family", [A], ledger.revision)
    if operation != "render":
        ledger.render(version, draw)
    if operation in ("authorize", "send", "record_release_check"):
        ledger.collect(version)
    if operation in ("send", "record_release_check"):
        fence = ledger.authorize(version, ledger.revision)
        if operation == "record_release_check":
            ledger.send(version, fence)
    args = {"render": (draw,), "authorize": (ledger.revision,), "record_release_check": (True,)}
    if operation == "send":
        args["send"] = (fence,)
    changes = ledger.db.total_changes
    with pytest.raises(ValueError, match="version_id.*int"):
        getattr(ledger, operation)(bad, *args.get(operation, ()))
    assert ledger.db.total_changes == changes


@pytest.mark.parametrize("card", [None, True, 7, b"card", "", "  ", "a\x00b"])
def test_card_must_be_nonempty_text_before_write(ledger, card):
    changes = ledger.db.total_changes
    with pytest.raises(ValueError, match="card.*string"):
        ledger.queue(card, [A], ledger.revision)
    assert ledger.db.total_changes == changes


def test_send_documents_at_most_once_delivery():
    from services.ledger import ledger

    assert "at-most-once" in ledger.__doc__
    assert "crash" in ledger.__doc__
