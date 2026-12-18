"""One trusted workshop per SQLite file. Each worker owns its connection.

send() provides at-most-once delivery. The release transaction clears the bytes.
A crash between commit and return loses that delivery. A retry cannot send it twice.
"""

import json
import re
import sqlite3
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from . import receipt, withdrawn_rules


class Denied(Exception):
    """Consent, revision or job state does not allow this action."""


@dataclass(frozen=True, repr=False)
class Fence:
    version_id: int
    revision: int


@dataclass(frozen=True)
class TakeBackResult:
    revision: int
    superseded: list[int]
    replacements: list[int]


@dataclass(frozen=True)
class Job:
    version: int
    card: str
    stage: str
    replaces: int | None


SCHEMA = Path(__file__).with_name("schema.sql").read_text()


def _asset(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("Expected a lowercase SHA-256 digest")
    return value


def _version_id(value):
    if type(value) is not int:
        raise ValueError("version_id must be a plain int")


def _host_render(recipe, staged, asset):
    from services.renderer_py import render, verify

    verdict = verify.verify(staged, render.manifest(recipe, staged), [asset])
    if not verdict.ok:
        raise Denied(verdict.check)
    if verdict.release_png != render.render(recipe):
        raise Denied("Clean reference changed")
    return verdict.release_png


class Ledger:
    def __init__(self, path, verify_release: Callable[[dict, bytes], bytes] | None = None):
        self._verify_release = verify_release
        if not path or str(path) == ":memory:":
            raise ValueError("Expected a private workshop file")
        try:
            Path(path).touch(mode=0o600, exist_ok=False)
        except FileExistsError:
            if Path(path).stat().st_mode & 0o077:
                raise PermissionError("Expected an owner-only workshop file") from None
        self.db = sqlite3.connect(path, isolation_level=None)
        try:
            if self.db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                raise RuntimeError("This ledger requires a file with WAL support")
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.executescript(SCHEMA)
            self._migrate_release_protocol()
        except BaseException:
            self.close()
            raise

    def _migrate_release_protocol(self):
        # CREATE TABLE IF NOT EXISTS leaves older tables untouched.
        def missing():
            return not self.db.execute(
                "SELECT 1 FROM pragma_table_info('versions') WHERE name='release_protocol'"
            ).fetchone()

        if missing():
            with self._write():
                if missing():  # Another opener may have upgraded the file.
                    self.db.execute(
                        """ALTER TABLE versions ADD COLUMN release_protocol TEXT CHECK (
                               release_protocol IS NULL OR (release_check IS 1 AND state='sent')
                           )"""
                    )

    def close(self):
        self.db.close()

    @contextmanager
    def _write(self):
        # Acquire the writer slot before reading any state used for a decision.
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    @contextmanager
    def holding_writes(self):
        """Hold the writer slot until the block ends: no grant, take-back or restore lands
        meanwhile. For a caller that must act outside the ledger (delete bytes) only while
        what it read here still holds. Read inside it; do not call a writing method."""
        with self._write():
            yield

    @property
    def revision(self):
        return self.db.execute(
            "SELECT COALESCE(MAX(revision),0) FROM events WHERE asset IS NOT NULL"
        ).fetchone()[0]

    def _consent(self, asset):
        return self.db.execute(
            "SELECT kind, revision FROM current_consent WHERE asset=?", (_asset(asset),)
        ).fetchone()

    def _change(self, asset, kind):
        rev = self.revision + 1
        self.db.execute("INSERT INTO events(revision,kind,asset) VALUES(?,?,?)", (rev, kind, asset))
        return rev

    def grant(self, asset_id):
        """An old initial grant request cannot undo a withdrawal."""
        with self._write():
            prior = self._consent(asset_id)
            if prior is None:
                return self._change(asset_id, "grant")
            if prior[0] == "withdraw":
                raise Denied("Explicit restoration required")
            return prior[1]

    def restore(self, asset_id, withdrawal_revision):
        with self._write():
            if type(withdrawal_revision) is not int or self._consent(asset_id) != (
                "withdraw",
                withdrawal_revision,
            ):
                raise Denied("Expected the current withdrawal")
            withdrawn_rules.remove(self.db, asset_id)
            return self._change(asset_id, "grant")

    def list_withdrawn(self):
        return withdrawn_rules.list_withdrawn(self.db)

    def _record(self, version, kind, rev):
        return self.db.execute(
            "INSERT INTO events(version,kind,revision) VALUES(?,?,?)",
            (version, kind, rev),
        ).lastrowid

    def pinned_recipe(self, card, asset_id) -> str | None:
        row = self.db.execute(
            "SELECT recipe FROM clean_recipes WHERE card=? AND asset=?", (card, _asset(asset_id))
        ).fetchone()
        return row[0] if row else None

    def pin_recipe(self, card, asset_id, recipe_json: str) -> None:
        """Save one immutable recipe before the first consent event for this asset."""
        if type(recipe_json) is not str:
            raise ValueError("Expected recipe text")
        with self._write():
            saved = self.pinned_recipe(card, asset_id)
            if saved == recipe_json:
                return
            if saved is not None or self._consent(asset_id) is not None:
                raise Denied("Save the clean recipe before granting access")
            self.db.execute(
                "INSERT INTO clean_recipes(card,asset,recipe) VALUES(?,?,?)",
                (card, asset_id, recipe_json),
            )

    def manifest(self, version):
        _version_id(version)
        rows = self.db.execute(
            """SELECT d.asset FROM versions v LEFT JOIN dependencies d ON d.version=v.id
               WHERE v.id=? ORDER BY d.asset""",
            (version,),
        ).fetchall()
        if not rows:
            raise Denied("Unknown version")
        return tuple(asset for (asset,) in rows if asset is not None)

    def pending(self):
        """Snapshot for a worker. Each operation rechecks the job at commit."""
        return [
            Job(*row)
            for row in self.db.execute(
                "SELECT version,card,stage,replaces FROM jobs ORDER BY version"
            )
        ]

    def sent_versions(self, asset_id):
        """List releases that a take-back cannot recall."""
        if self._consent(asset_id) is None:
            raise Denied("Unknown asset")
        return [
            row[0]
            for row in self.db.execute(
                """SELECT v.id FROM versions v JOIN dependencies d ON d.version=v.id
                   WHERE d.asset=? AND v.state='sent' ORDER BY v.id""",
                (asset_id,),
            )
        ]

    def _enqueue(self, card, assets, rev, replaces=None):
        version = self.db.execute(
            """INSERT INTO versions(card,replaces,withdrawal_revision,state)
               VALUES(?,?,?,'render')""",
            (card, replaces, rev if replaces is not None else None),
        ).lastrowid
        for asset in assets:
            grant = self._consent(asset)
            if not grant or grant[0] != "grant":
                raise Denied("Missing active grant")
            self.db.execute("INSERT INTO dependencies VALUES(?,?,?)", (version, asset, grant[1]))
        self._record(version, "queue", rev)
        return version

    def queue(self, card, assets, expected_revision):
        """Register all inputs before giving a render job to a worker."""
        if type(card) is not str or not card.strip() or "\x00" in card:
            raise ValueError("card must be a nonempty string without nulls")
        inputs = sorted({_asset(a) for a in assets})
        with self._write():
            self._expect(expected_revision)
            return self._enqueue(card, inputs, expected_revision)

    def take_back(
        self, asset_id, rules=withdrawn_rules.UNSET, *, rule=withdrawn_rules.UNSET
    ) -> TakeBackResult:
        """Pair pending versions with their replacements in the same write."""
        rules = withdrawn_rules.validate(rules, rule)
        with self._write():
            prior = self._consent(asset_id)
            if prior is None:
                raise Denied("Unknown asset")
            if prior[0] == "withdraw":
                withdrawn_rules.add(self.db, asset_id, prior[1], rules)
                return TakeBackResult(prior[1], [], [])
            controls = self.db.execute(
                """SELECT v.id,v.digest FROM versions v
                   WHERE v.card IN (
                       SELECT used.card FROM versions used
                       JOIN dependencies d ON d.version=used.id WHERE d.asset=?
                   ) AND NOT EXISTS (SELECT 1 FROM dependencies WHERE version=v.id)""",
                (asset_id,),
            ).fetchall()
            rev = self._change(asset_id, "withdraw")
            self.db.executemany(
                """INSERT INTO withdrawal_snapshots(withdrawal_revision,version_id,digest)
                   VALUES(?,?,?)""",
                ((rev, version, digest) for version, digest in controls),
            )
            withdrawn_rules.add(self.db, asset_id, rev, rules)
            affected = self.db.execute(
                """SELECT v.id, v.card FROM versions v
                   JOIN dependencies d ON d.version=v.id
                   WHERE d.asset=? AND v.state IN ('render','collect','deliver')
                   ORDER BY v.id""",
                (asset_id,),
            ).fetchall()
            replacements = []
            for old, card in affected:
                self.db.execute(
                    "UPDATE versions SET state='superseded',candidate=NULL WHERE id=?",
                    (old,),
                )
                self._record(old, "supersede", rev)
                remaining = [a for a in self.manifest(old) if a != asset_id]
                new = self._enqueue(card, remaining, rev, replaces=old)
                replacements.append(new)
            return TakeBackResult(rev, [old for old, _ in affected], replacements)

    def _expect(self, rev):
        if type(rev) is not int or rev != self.revision:
            raise Denied("Stale revision")

    def _check(self, version, stage):
        # Fail closed if a grant is absent, withdrawn or replaced.
        row = self.db.execute(
            """SELECT candidate,digest,replaces FROM versions WHERE id=? AND state=?
               AND NOT EXISTS (
                   SELECT 1 FROM dependencies d
                   LEFT JOIN current_consent c ON c.asset=d.asset
                   WHERE d.version=versions.id AND
                     (c.kind IS NOT 'grant' OR c.revision != d.grant_revision)
               )""",
            (version, stage),
        ).fetchone()
        if row is None:
            raise Denied("Inactive job or invalid grant")
        return row

    def render(self, version, renderer):
        """Run trusted rendering outside the lock. Discard late completions."""
        _version_id(version)
        self._check(version, "render")
        inputs = self.manifest(version)
        try:
            data = renderer(inputs)
            if not isinstance(data, bytes) or not data:
                raise ValueError("Expected nonempty card bytes")
        except Exception:
            # A late failure must not override a competing worker's success.
            with self._write():
                self.db.execute(
                    """INSERT INTO failed_builds(version_id)
                       SELECT id FROM versions
                       WHERE id=? AND replaces IS NOT NULL AND state='render'
                       ON CONFLICT DO NOTHING""",
                    (version,),
                )
            raise
        digest = sha256(data).hexdigest()
        with self._write():
            self._check(version, "render")
            self.db.execute("DELETE FROM failed_builds WHERE version_id=?", (version,))
            self.db.execute(
                "UPDATE versions SET state='collect',candidate=?,digest=? WHERE id=?",
                (data, digest, version),
            )
            self._record(version, "render", self.revision)

    def mark_failed(self, version_id):
        """Count a rejected replacement only while its job is still pending."""
        if type(version_id) is not int or not 0 < version_id < 2**63:
            raise Denied("Expected a pending replacement")
        with self._write():
            job = self.db.execute(
                "SELECT 1 FROM jobs WHERE version=? AND replaces IS NOT NULL", (version_id,)
            ).fetchone()
            if job is None:
                raise Denied("Expected a pending replacement")
            self.db.execute(
                "INSERT INTO failed_builds(version_id) VALUES(?) ON CONFLICT DO NOTHING",
                (version_id,),
            )

    def version_digest(self, version):
        """The rendered card's stored SHA-256, or None before render or for an unknown id."""
        if type(version) is not int or not 0 < version < 2**63:
            raise ValueError("version_id must be a positive int")
        row = self.db.execute("SELECT digest FROM versions WHERE id=?", (version,)).fetchone()
        return row[0] if row else None

    @staticmethod
    def _verified(row):
        data, digest, _ = row
        if not isinstance(data, bytes) or not data or sha256(data).hexdigest() != digest:
            raise Denied("Card digest mismatch")
        return data

    def check_staged(self, version_id, stage, verify) -> str:
        """Run the trusted verifier again after a restart. Return only the checked digest."""
        _version_id(version_id)
        if stage not in ("collect", "deliver"):
            raise Denied("Expected a staged replacement")
        row = self._check(version_id, stage)
        if row[2] is None:
            raise Denied("Expected a staged replacement")
        data = self._verified(row)
        if verify(data) != data:
            raise Denied("Expected the host encoding")
        return row[1]

    def collect(self, version):
        _version_id(version)
        with self._write():
            self._verified(self._check(version, "collect"))
            self.db.execute("UPDATE versions SET state='deliver' WHERE id=?", (version,))
            self._record(version, "collect", self.revision)

    def authorize(self, version_id, expected_revision) -> Fence:
        """Reserve delivery at this revision. A retry returns the same fence."""
        _version_id(version_id)
        with self._write():
            self._expect(expected_revision)
            self._check(version_id, "deliver")
            fence = Fence(version_id, expected_revision)
            if not self._authorized(fence):
                self._record(version_id, "authorize", expected_revision)
            return fence

    def _authorized(self, fence):
        return (
            self.db.execute(
                """SELECT 1 FROM events
                   WHERE version=? AND revision=? AND kind='authorize'""",
                (fence.version_id, fence.revision),
            ).fetchone()
            is not None
        )

    def _replacement_digest(self, version_id) -> str | None:
        """Verify outside the writer lock. Only originals need no recipe."""
        row = self.db.execute(
            """SELECT e.asset,r.recipe FROM versions v
               LEFT JOIN events e ON e.revision=v.withdrawal_revision AND e.kind='withdraw'
               LEFT JOIN clean_recipes r ON r.card=v.card AND r.asset=e.asset
               WHERE v.id=? AND v.replaces IS NOT NULL""",
            (version_id,),
        ).fetchone()
        if row is None:
            return None
        asset, saved = row
        if saved is None:
            raise Denied("Missing clean recipe")

        def verify(staged):
            try:
                recipe = json.loads(saved)
                if not isinstance(recipe, dict):
                    raise Denied("Invalid clean recipe")
                if self._verify_release is None:
                    return _host_render(recipe, staged, asset)
                return self._verify_release(recipe, staged)
            except Denied:
                raise
            except Exception as exc:
                raise Denied("Release verification failed") from exc

        return self.check_staged(version_id, "deliver", verify)

    def send(self, version_id, fence: Fence) -> bytes:
        """Commit local release once. Return bytes only after the commit."""
        _version_id(version_id)
        _version_id(fence.version_id)
        if fence.version_id != version_id:
            raise Denied("Fence belongs to another version")
        checked_digest = self._replacement_digest(version_id)
        with self._write():
            self._expect(fence.revision)
            if not self._authorized(fence):
                raise Denied("No authorization for this version and revision")
            row = self._check(version_id, "deliver")
            _, digest, replaces = row
            data = self._verified(row)
            if replaces is not None and checked_digest != digest:
                raise Denied("Replacement digest changed")
            checked = replaces is not None
            self.db.execute(
                """UPDATE versions SET state='sent',candidate=NULL,
                   release_check=?,release_protocol=? WHERE id=?""",
                (1 if checked else None, receipt.RELEASE_PROTOCOL if checked else None, version_id),
            )
            if checked:
                self.db.execute("DELETE FROM failed_builds WHERE version_id=?", (version_id,))
            seq = self._record(version_id, "send", fence.revision)
            self.db.execute(
                "INSERT INTO releases(seq,released_at) VALUES(?,?)",
                (seq, datetime.now(UTC).isoformat()),
            )
        return data

    def releases(self) -> list[tuple[int, int, str | None]]:
        """List sends in commit order. Older sends have no recorded UTC time."""
        return self.db.execute(
            """SELECT e.version,e.revision,r.released_at
               FROM events e LEFT JOIN releases r ON r.seq=e.seq
               WHERE e.kind='send' ORDER BY e.seq"""
        ).fetchall()

    def _current_card(self, version_id):
        if type(version_id) is not int or not 0 < version_id < 2**63:
            return None
        return self.db.execute(
            """WITH RECURSIVE chain(id) AS (
                   SELECT id FROM versions WHERE id=?
                   UNION ALL
                   SELECT v.id FROM versions v JOIN chain ON v.replaces=chain.id
               )
               SELECT v.id, v.state, v.replaces, v.release_check=1 AND v.release_protocol=?,
                      EXISTS(SELECT 1 FROM dependencies WHERE version=v.id)
               FROM chain JOIN versions v ON v.id=chain.id
               WHERE v.state != 'superseded'""",
            (version_id, receipt.RELEASE_PROTOCOL),
        ).fetchone()

    def release_state(self, version_id) -> str:
        """Follow the chain. A rendered replacement still needs a checked send."""
        row = self._current_card(version_id)
        if row is not None:
            _, stage, replaces, checked, _ = row
            if replaces is not None:
                return "rebuilt" if stage == "sent" and checked == 1 else "not rebuilt"
            if stage == "sent":
                return "already sent"
        raise Denied("Expected a withdrawn or sent card")

    def card_state(self, version_id):
        """Follow replacements for a retired id. Only a direct release is already sent."""
        row = self._current_card(version_id)
        if row is None:
            return "unknown"
        current, stage, replaces, _, has_picture = row
        if current == version_id and stage == "sent":
            return "already_sent"
        if replaces is not None:
            return "not_rebuilt_yet" if stage == "render" else "rebuilt"
        return "has_picture" if has_picture else "untouched"

    def record_release_check(self, version_id, passed: bool):
        """Record a failed check on an unchecked legacy send. A retry is harmless."""
        _version_id(version_id)
        if type(passed) is not bool:
            raise ValueError("Expected a boolean release check")
        if passed:
            raise Denied("Only send can record a passed check")
        with self._write():
            updated = self.db.execute(
                """UPDATE versions SET release_check=0 WHERE id=? AND state='sent'
                   AND (release_check IS NULL OR release_check=0)""",
                (version_id,),
            )
            if not updated.rowcount:
                raise Denied("Expected a sent version without a conflicting check")

    def accounting(self, asset_id, withdrawal_revision) -> dict:
        """Read one receipt. F aliases failed, excluding pending work.

        S counts prior sends that cannot be recalled. Only replacements enter N.
        K counts checked successes. K + failed + pending + unverified must equal N.
        """
        rev = withdrawal_revision
        if type(rev) is not int:
            raise Denied("Unknown withdrawal")
        with self.db:
            self.db.execute("BEGIN")
            event = self.db.execute(
                "SELECT seq FROM events WHERE asset=? AND revision=? AND kind='withdraw'",
                (_asset(asset_id), rev),
            ).fetchone()
            if event is None:
                raise Denied("Unknown withdrawal")
            return receipt.read(self.db, asset_id, rev, event[0])
