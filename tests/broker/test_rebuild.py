"""Exercise the real ledger, including interrupted and competing workers."""

import json
from contextlib import closing
from io import BytesIO
from unittest.mock import Mock

import pytest
from PIL import Image

from services.broker.rebuild import prepare_card, queue_card, rebuild_after
from services.ledger import Denied, Fence, Ledger
from services.renderer_py import render as cards
from services.renderer_py import verify as gate
from tests.ledger.helpers import A, B, draw, legacy_send, legacy_workshop, rows
from tests.renderer.fixtures import snowman
from tests.renderer.test_verify import ATTACKS, contaminate


@pytest.fixture
def ledger(tmp_path):
    with closing(Ledger(tmp_path / "work.sqlite")) as db:
        yield db


def withdraw(db):
    prepare_card(db, "card", A, "globe-v1")
    old = db.queue("card", [A], db.grant(A))
    result = db.take_back(A)
    return old, result.replacements[0], result.revision


def receipt(db, rev, result, passed, failed):
    report = db.accounting(A, rev)
    assert report["pending"] == report["D"] == 0
    assert result.N == report["N"] == passed + failed
    assert result.K == report["K"] == passed
    assert result.F == report["F"] == failed
    assert set(result.reasons) == {
        row["old_version_id"] for row in report["rows"] if row["status"] == "failed"
    }


def test_old_positive_is_unverified_and_never_retried(tmp_path):
    path = tmp_path / "legacy.sqlite"
    legacy_workshop(path)
    with closing(Ledger(path)) as ledger:
        rev = ledger.revision
        report = ledger.accounting(A, rev)
        [row] = report["rows"]
        assert row["status"] == "unverified"
        assert report["N"] == report["unverified"] == 1
        assert report["K"] == report["F"] == report["pending"] == 0
        assert ledger.release_state(row["old_version_id"]) == "not rebuilt"
        assert ledger.releases() == [(row["replacement_version_id"], rev, None)]
        before = list(ledger.db.iterdump())
        ledger.authorize = Mock(wraps=ledger.authorize)
        ledger.send = Mock(wraps=ledger.send)
        result = rebuild_after(ledger, A, rev)
        ledger.authorize.assert_not_called()
        ledger.send.assert_not_called()
        assert result.N == result.unverified == 1
        assert result.K == result.F == 0
        assert result.reasons == {row["old_version_id"]: "unverified"}
        assert list(ledger.db.iterdump()) == before
        assert ledger.accounting(A, rev) == report


def test_rebuild_keeps_the_pinned_greeting(ledger):
    photo = snowman()
    asset = cards.digest(photo)
    template = "post-v1"
    clean = {**cards.approved_recipe(template), "greeting": "Thanks for every letter!"}
    ledger.pin_recipe(template, asset, json.dumps(clean))
    original = queue_card(ledger, template, asset, ledger.grant(asset))
    png = cards.render(cards.grant(clean, asset), {asset: photo})
    ledger.render(original, lambda _: png)
    ledger.collect(original)
    assert ledger.version_digest(original) == cards.digest(png)
    batch = ledger.take_back(asset)
    [new] = batch.replacements
    report = rebuild_after(ledger, asset, batch.revision)
    assert report.K == 1 and not report.reasons
    assert ledger.manifest(new) == ()
    assert ledger.version_digest(new) == cards.digest(cards.render(clean))
    assert ledger.releases()[-1][0] == new


def test_refused_greeting_cannot_be_queued_or_rebuilt(ledger):
    template = "globe-v1"
    bad = {**cards.approved_recipe(template), "greeting": "Smile for us!"}
    ledger.pin_recipe(template, A, json.dumps(bad))
    rev = ledger.grant(A)
    with pytest.raises(Denied, match="Approved recipe changed"):
        queue_card(ledger, template, A, rev)
    old = ledger.queue(template, [A], rev)
    batch = ledger.take_back(A)
    report = rebuild_after(ledger, A, batch.revision)
    assert report.reasons == {old: "Approved recipe changed"}
    assert ledger.releases() == []


def test_rebuild_sends_only_version_and_fence(ledger):
    api = Mock(spec_set=Ledger, wraps=ledger)
    prepare_card(api, "card", A, "globe-v1")
    queue_card(api, "card", A, ledger.grant(A))
    batch = ledger.take_back(A)
    api.revision = batch.revision
    receipt(ledger, batch.revision, rebuild_after(api, A, batch.revision), 1, 0)
    [version] = batch.replacements
    api.send.assert_called_once_with(version, Fence(version, batch.revision))
    api.record_release_check.assert_not_called()


def test_default_send_verifies_real_render_and_marks_protocol(ledger, monkeypatch):
    _, new, rev = withdraw(ledger)
    recipe = cards.approved_recipe("globe-v1")
    png = cards.render(recipe)
    ledger.render(new, lambda _: png)
    ledger.collect(new)
    verify = Mock(wraps=gate.verify)
    monkeypatch.setattr(gate, "verify", verify)
    assert ledger.send(new, ledger.authorize(new, rev)) == png
    verify.assert_called_once_with(png, cards.manifest(recipe, png), [A])
    assert rows(ledger, "SELECT release_check,release_protocol FROM versions WHERE id=?", new) == [
        (1, "host-render-v2")
    ]


def test_default_send_requires_fresh_render(ledger, monkeypatch):
    _, new, rev = withdraw(ledger)
    recipe = cards.approved_recipe("globe-v1")
    png = cards.render(recipe)
    assert gate.verify(png, cards.manifest(recipe, png), [A]).ok
    ledger.render(new, lambda _: png)
    ledger.collect(new)
    fence = ledger.authorize(new, rev)
    monkeypatch.setattr(cards, "render", lambda _: b"changed")
    with pytest.raises(Denied, match="Clean reference changed"):
        ledger.send(new, fence)
    assert ledger.releases() == []
    assert ledger.accounting(A, rev)["rows"][0]["release_check"] is None


def test_restore_still_allows_the_clean_replacement_for_the_old_withdrawal(ledger):
    _, new, rev = withdraw(ledger)
    restored = ledger.restore(A, rev)
    receipt(ledger, rev, rebuild_after(ledger, A, rev), 1, 0)
    assert ledger.manifest(new) == ()
    clean = cards.render(cards.approved_recipe("globe-v1"))
    assert ledger.version_digest(new) == cards.digest(clean)
    assert [(v, r) for v, r, _ in ledger.releases()] == [(new, restored)]


def test_revision_changes_between_authorize_and_send(ledger, tmp_path, monkeypatch):
    old, new, rev = withdraw(ledger)
    authorize = ledger.authorize

    def race(version, expected_revision):
        fence = authorize(version, expected_revision)
        with closing(Ledger(tmp_path / "work.sqlite")) as other:
            other.grant(B)
        return fence

    with monkeypatch.context() as patch:
        patch.setattr(ledger, "authorize", race)
        result = rebuild_after(ledger, A, rev)
    receipt(ledger, rev, result, 0, 1)
    assert "stale" in result.reasons[old].lower()
    assert rows(ledger, "SELECT version FROM events WHERE kind='authorize'") == [(new,)]
    assert not rows(ledger, "SELECT version FROM events WHERE kind='send'")
    receipt(ledger, rev, rebuild_after(ledger, A, rev), 1, 0)


def test_late_renderer_failure_cannot_undo_another_worker(ledger, tmp_path):
    _, new, rev = withdraw(ledger)

    def late(_recipe):
        with closing(Ledger(tmp_path / "work.sqlite")) as winner:
            receipt(winner, rev, rebuild_after(winner, A, rev), 1, 0)
        raise TimeoutError

    receipt(ledger, rev, rebuild_after(ledger, A, rev, late), 1, 0)
    assert rows(ledger, "SELECT version FROM events WHERE kind='send'") == [(new,)]


def test_retry_skips_a_committed_checked_send(ledger, tmp_path, monkeypatch):
    _, new, rev = withdraw(ledger)
    send = ledger.send

    def crash(*args, **kwargs):
        send(*args, **kwargs)
        raise SystemExit

    monkeypatch.setattr(ledger, "send", crash)
    with pytest.raises(SystemExit):
        rebuild_after(ledger, A, rev)
    assert rows(ledger, "SELECT version FROM events WHERE kind='send'") == [(new,)]
    with closing(Ledger(tmp_path / "work.sqlite")) as restarted:
        assert restarted.accounting(A, rev)["rows"][0]["status"] == "passed"
        changes = restarted.db.total_changes
        restarted.authorize = Mock(wraps=restarted.authorize)
        restarted.send = Mock(wraps=restarted.send)
        receipt(restarted, rev, rebuild_after(restarted, A, rev), 1, 0)
        restarted.authorize.assert_not_called()
        restarted.send.assert_not_called()
        assert restarted.db.total_changes == changes
        assert rows(restarted, "SELECT version FROM events WHERE kind='send'") == [(new,)]


def test_prepare_before_grant_and_never_change_the_recipe(ledger, tmp_path, monkeypatch):
    old, _, rev = withdraw(ledger)
    with pytest.raises(Denied):
        prepare_card(ledger, "card", A, "post-v1")
    ledger.grant(B)
    with pytest.raises(Denied):
        prepare_card(ledger, "late", B, "foil-v1")
    path = tmp_path / "globe.json"
    path.write_text((cards.RECIPES / path.name).read_text().replace("village", "fir"))
    monkeypatch.setattr(cards, "RECIPES", tmp_path)
    renderer = Mock()
    result = rebuild_after(ledger, A, rev, renderer)
    renderer.assert_not_called()
    receipt(ledger, rev, result, 0, 1)
    assert "recipe" in result.reasons[old]


def test_queued_interrupted_and_ready_use_only_saved_recipes(ledger, tmp_path, monkeypatch):
    for card in cards.CARDS:
        prepare_card(ledger, card, A, card)
    rev = ledger.grant(A)
    control = ledger.queue(cards.CARDS[0], [], rev)
    ledger.render(control, draw)
    before = ledger.version_digest(control)
    queued, interrupted, ready = [ledger.queue(card, [A], rev) for card in cards.CARDS]
    ledger.render(ready, draw)
    ledger.collect(ready)

    def interrupt(_):
        with closing(Ledger(tmp_path / "work.sqlite")) as other:
            assert other.take_back(A).superseded == [queued, interrupted, ready]
        return draw([A])

    with pytest.raises(Denied):
        ledger.render(interrupted, interrupt)

    def forbidden(*args, **kwargs):
        pytest.fail("read a withdrawn picture")

    for module in (cards, gate):
        monkeypatch.setattr(module, "decode_photo", forbidden)
    seen = []

    def clean_only(recipe):
        seen.append(recipe)
        return cards.render(recipe)

    with closing(Ledger(tmp_path / "work.sqlite")) as offline:
        rev = offline.take_back(A).revision
        result = rebuild_after(offline, A, rev, clean_only)
        receipt(offline, rev, result, 3, 0)
        assert seen == [cards.approved_recipe(card) for card in cards.CARDS]
        assert offline.accounting(A, rev)["U_candidates"] == [control]
        assert offline.version_digest(control) == before == cards.digest(draw([]))
        receipt(offline, rev, rebuild_after(offline, A, rev, forbidden), 3, 0)


@pytest.mark.parametrize("name,expected", ATTACKS)
def test_block_before_send(ledger, name, expected, monkeypatch):
    photo = snowman()
    asset = cards.digest(photo)
    prepare_card(ledger, "card", asset, "globe-v1")
    old = ledger.queue("card", [asset], ledger.grant(asset))
    result = ledger.take_back(asset)
    [new] = result.replacements
    record = Mock(wraps=ledger.mark_failed)
    monkeypatch.setattr(ledger, "mark_failed", record)
    dirty = contaminate(name, cards.render(cards.approved_recipe("globe-v1")), photo)
    outcome = rebuild_after(ledger, asset, result.revision, lambda _: dirty)
    record.assert_called_once_with(new)
    assert outcome.reasons == {old: expected}
    report = ledger.accounting(asset, result.revision)
    assert report["N"] == report["F"] == outcome.F == 1
    assert report["pending"] == report["K"] == outcome.K == 0
    assert ledger.version_digest(new) is None
    assert not rows(ledger, "SELECT version FROM events WHERE kind IN ('authorize','send')")


@pytest.mark.parametrize("error", [TimeoutError, RuntimeError])
def test_renderer_errors_do_not_hide_missing_or_successful_jobs(ledger, error):
    prepare_card(ledger, "card", A, "post-v1")
    rev = ledger.grant(A)
    missing, failed, _ = [ledger.queue(card, [A], rev) for card in ("missing", "card", "card")]
    rev = ledger.take_back(A).revision
    png = cards.render(cards.approved_recipe("post-v1"))
    result = rebuild_after(ledger, A, rev, Mock(side_effect=[error(), png]))
    receipt(ledger, rev, result, 1, 2)
    assert "recipe" in result.reasons[missing]
    assert error.__name__ in result.reasons[failed]
    receipt(ledger, rev, rebuild_after(ledger, A, rev), 2, 1)


@pytest.mark.parametrize("collected", [True, False])
def test_recheck_staged_bytes_on_restart(tmp_path, collected):
    path = tmp_path / "work.sqlite"
    with closing(Ledger(path)) as ledger:
        old, new, rev = withdraw(ledger)
        ledger.render(new, lambda _: b"unchecked")
        if collected:
            ledger.collect(new)
    with closing(Ledger(path)) as restarted:
        result = rebuild_after(restarted, A, rev)
        receipt(restarted, rev, result, 0, 1)
        assert result.reasons[old].startswith("container:")
        assert not rows(restarted, "SELECT version FROM events WHERE kind='send'")


@pytest.mark.parametrize("stage", ["collect", "deliver"])
def test_fresh_render_required_before_authorization(ledger, stage, monkeypatch):
    old, new, rev = withdraw(ledger)
    recipe = cards.approved_recipe("globe-v1")
    png = cards.render(recipe)
    assert gate.verify(png, cards.manifest(recipe, png), [A]).ok
    ledger.render(new, lambda _: png)
    if stage == "deliver":
        ledger.collect(new)
    monkeypatch.setattr(cards, "render", lambda _: b"changed")

    result = rebuild_after(ledger, A, rev)
    receipt(ledger, rev, result, 0, 1)
    assert result.reasons == {old: "Clean reference changed"}
    assert not rows(ledger, "SELECT version FROM events WHERE kind IN ('authorize','send')")
    assert ledger.releases() == []


@pytest.mark.parametrize("direct", [False, True])
def test_only_host_encoding_is_released(ledger, direct):
    _, new, rev = withdraw(ledger)
    png = cards.render(cards.approved_recipe("globe-v1"))
    out = BytesIO()
    with Image.open(BytesIO(png)) as image:
        image.save(out, format="PNG", compress_level=1)
    assert out.getvalue() != png
    if direct:
        ledger.render(new, lambda _: out.getvalue())
        ledger.collect(new)
        fence = ledger.authorize(new, rev)
        with pytest.raises(Denied, match="host encoding"):
            ledger.send(new, fence)
        assert ledger.releases() == []
        return
    receipt(ledger, rev, rebuild_after(ledger, A, rev, lambda _: out.getvalue()), 1, 0)
    assert ledger.version_digest(new) == cards.digest(png)


def test_swap_of_bytes_and_digest_after_authorize_rolls_back(ledger, monkeypatch):
    _, new, rev = withdraw(ledger)
    authorize = ledger.authorize

    def swap(version, revision):
        fence = authorize(version, revision)
        ledger.db.execute(
            "UPDATE versions SET candidate=?, digest=? WHERE id=?",
            (b"other", cards.digest(b"other"), version),
        )
        return fence

    monkeypatch.setattr(ledger, "authorize", swap)
    receipt(ledger, rev, rebuild_after(ledger, A, rev), 0, 1)
    assert ledger.card_state(new) != "already_sent"
    assert not rows(ledger, "SELECT version FROM events WHERE kind='send'")


def test_unchecked_external_send_is_never_certified_on_retry(ledger):
    old, new, rev = withdraw(ledger)
    ledger.render(new, draw)
    ledger.collect(new)
    legacy_send(ledger, new)
    result = rebuild_after(ledger, A, rev)
    receipt(ledger, rev, result, 0, 1)
    assert "unchecked" in result.reasons[old].lower()


def test_other_worker_advances_failed_job_while_batch_finishes(ledger, tmp_path):
    prepare_card(ledger, "job", A, "foil-v1")
    rev = ledger.grant(A)
    for _ in range(2):
        ledger.queue("job", [A], rev)
    batch = ledger.take_back(A)
    first, _ = batch.replacements

    def concurrent(recipe):
        if ledger.accounting(A, batch.revision)["failed"] == 0:
            raise TimeoutError
        with closing(Ledger(tmp_path / "work.sqlite")) as other:
            other.render(first, lambda _: cards.render(recipe))
        return cards.render(recipe)

    receipt(ledger, batch.revision, rebuild_after(ledger, A, batch.revision, concurrent), 1, 1)
    receipt(ledger, batch.revision, rebuild_after(ledger, A, batch.revision), 2, 0)


def test_queue_needs_prepared_card_and_current_revision(ledger):
    prepare_card(ledger, "card", A, "globe-v1")
    rev = ledger.grant(A)
    with pytest.raises(Denied, match="recipe"):
        queue_card(ledger, "unprepared", A, rev)
    with pytest.raises(Denied, match="revision"):
        queue_card(ledger, "card", A, rev - 1)
    version = queue_card(ledger, "card", A, rev)
    assert ledger.manifest(version) == (A,)
    assert [job.version for job in ledger.pending()] == [version]
