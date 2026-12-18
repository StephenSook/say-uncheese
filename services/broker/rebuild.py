"""Pin a clean card before granting access. Rebuild from the withdrawal receipt."""

import json
import sqlite3
from copy import deepcopy
from dataclasses import dataclass

from services.ledger import Denied, Ledger
from services.renderer_py import render as cards
from services.renderer_py import verify as gate


@dataclass(frozen=True)
class RebuildResult:
    N: int
    K: int
    F: int
    reasons: dict[int, str]  # Original version ids.


def prepare_card(ledger: Ledger, card: str, asset_id: str, template: str) -> None:
    """Use the same card id for this call and Ledger.queue after the grant."""
    if template not in cards.CARDS:
        raise ValueError("Expected a picture card")
    clean = cards.approved_recipe(template)
    recipe = json.dumps(clean, sort_keys=True)
    ledger.pin_recipe(card, asset_id, recipe)


def _recipe(ledger, card, asset):
    saved = ledger.pinned_recipe(card, asset)
    if saved is None:
        raise Denied("Missing clean recipe")
    recipe = json.loads(saved)
    if recipe != cards.approved_recipe(recipe["template"]):
        raise Denied("Approved recipe changed")
    return recipe


def queue_card(ledger: Ledger, card: str, asset_id: str, expected_revision: int) -> int:
    """Queue only a card whose immutable recipe was saved before the grant."""
    _recipe(ledger, card, asset_id)
    return ledger.queue(card, [asset_id], expected_revision)


def _verified(recipe, candidate, asset):
    verdict = gate.verify(candidate, cards.manifest(recipe, candidate), [asset])
    if not verdict.ok:
        raise Denied(verdict.check)
    # The verifier may cache a reference. Require a fresh host render too.
    if verdict.release_png != cards.render(recipe):
        raise Denied("Clean reference changed")
    return verdict.release_png


def _rebuild(ledger, job, asset, renderer, expected_revision):
    recipe = _recipe(ledger, job.card, asset)
    version = job.version
    if job.stage == "render":
        digest = None

        def clean(_inputs):
            nonlocal digest
            data = _verified(recipe, renderer(deepcopy(recipe)), asset)
            digest = cards.digest(data)
            return data

        ledger.render(version, clean)
    else:
        digest = ledger.check_staged(
            version, job.stage, lambda data: _verified(recipe, data, asset)
        )
    if job.stage != "deliver":
        ledger.collect(version)
    fence = ledger.authorize(version, expected_revision)
    ledger.send(version, fence, host_checked_digest=digest)


def _failed(ledger, version):
    try:
        ledger.mark_failed(version)
    except Denied:
        # A concurrent send or withdrawal can retire the job. Read its receipt below.
        pass


def rebuild_after(ledger: Ledger, asset_id, withdrawal_revision, renderer=cards.render):
    """Process just this receipt, including work left by an interrupted worker."""
    report = ledger.accounting(asset_id, withdrawal_revision)
    # A restore still allows this withdrawal's clean replacement because it has no picture.
    expected_revision = ledger.revision
    jobs = {job.version: job for job in ledger.pending()}
    errors = {}
    for row in report["rows"]:
        if row["status"] == "passed":
            continue
        version = row["replacement_version_id"]
        if row["sent_revision"] is not None:
            # Older ledgers could commit a send without a verdict. Never certify it on retry.
            ledger.record_release_check(version, False)
            errors[row["old_version_id"]] = "Unchecked or failed release"
            continue
        if version not in jobs:
            errors[row["old_version_id"]] = "Superseded by another withdrawal"
            continue
        try:
            _rebuild(ledger, jobs[version], asset_id, renderer, expected_revision)
        except Exception as exc:
            if isinstance(exc, sqlite3.Error) and not isinstance(exc, sqlite3.IntegrityError):
                raise
            _failed(ledger, version)
            reason = str(exc) if isinstance(exc, Denied) else type(exc).__name__
            errors[row["old_version_id"]] = reason
    report = ledger.accounting(asset_id, withdrawal_revision)
    if report["pending"]:
        # A concurrent render can clear a failure once when it advances to collect.
        for row in report["rows"]:
            if row["status"] == "pending":
                _failed(ledger, row["replacement_version_id"])
        report = ledger.accounting(asset_id, withdrawal_revision)
        if report["pending"]:
            raise RuntimeError("Withdrawal still has unfinished work")
    reasons = {
        row["old_version_id"]: errors.get(row["old_version_id"], "Incomplete replacement")
        for row in report["rows"]
        if row["status"] != "passed"
    }
    return RebuildResult(report["N"], report["K"], report["F"], reasons)
