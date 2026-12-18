"""Read the evidence for a single withdrawal in the caller's read transaction."""

from collections import Counter

RELEASE_PROTOCOL = "host-render-v2"


def _replacements(db, rev):
    # Count retired jobs separately. A missing replacement must fail the receipt.
    total = db.execute(
        "SELECT COUNT(*) FROM events WHERE kind='supersede' AND revision=?", (rev,)
    ).fetchone()[0]
    rows = []
    for old, new, stage, sent, check, protocol, broken in db.execute(
        """SELECT v.replaces,v.id,v.state,e.revision,v.release_check,v.release_protocol,f.version_id
           FROM versions v
           LEFT JOIN events e ON e.version=v.id AND e.kind='send'
           LEFT JOIN failed_builds f ON f.version_id=v.id
           WHERE v.withdrawal_revision=? ORDER BY v.replaces""",
        (rev,),
    ):
        if (stage == "sent") != (sent is not None):
            raise RuntimeError("Withdrawal accounting found an inconsistent send")
        if sent is not None and check == 1:
            status = "passed" if protocol == RELEASE_PROTOCOL else "unverified"
        elif stage == "superseded" or broken is not None or check == 0:
            status = "failed"
        else:
            status = "pending"
        rows.append(
            dict(
                withdrawal_revision=rev,
                old_version_id=old,
                replacement_version_id=new,
                sent_revision=sent,
                release_check=None if check is None else bool(check),
                status=status,
            )
        )
    counts = Counter(row["status"] for row in rows)
    passed, failed, pending = counts["passed"], counts["failed"], counts["pending"]
    unverified = counts["unverified"]
    if passed + failed + pending + unverified != total:
        raise RuntimeError("Withdrawal accounting does not cover every superseded version")
    return dict(
        N=total,
        K=passed,
        failed=failed,
        F=failed,
        pending=pending,
        unverified=unverified,
        rows=rows,
    )


def _snapshots(db, asset_id, rev, withdrawal_seq):
    saved = db.execute(
        """SELECT s.version_id,s.digest,v.digest FROM withdrawal_snapshots s
           JOIN versions v ON v.id=s.version_id
           WHERE s.withdrawal_revision=? ORDER BY s.version_id""",
        (rev,),
    ).fetchall()
    if (
        saved
        or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='unchanged_versions'"
        ).fetchone()
    ):
        return saved

    # Older ledgers only saved known digests. Use the queue history to recover
    # the original card scope. Never use today's digest as the missing baseline.
    return db.execute(
        """SELECT v.id,s.digest,v.digest FROM versions v
           JOIN events q ON q.version=v.id AND q.kind='queue' AND q.seq<?
           LEFT JOIN unchanged_versions s ON s.version_id=v.id AND s.withdrawal_revision=?
           WHERE v.card IN (
               SELECT used.card FROM versions used
               JOIN dependencies d ON d.version=used.id
               JOIN events e ON e.version=used.id AND e.kind='queue'
               WHERE d.asset=? AND e.seq<?
           ) AND NOT EXISTS (SELECT 1 FROM dependencies WHERE version=v.id)
           ORDER BY v.id""",
        (withdrawal_seq, rev, asset_id, withdrawal_seq),
    )


def _controls(snapshots):
    rows = []
    for version, before, current in snapshots:
        if before is None:
            status = "unknown"
        else:
            status = "unchanged" if before == current else "changed"
        rows.append(
            dict(version_id=version, snapshot_digest=before, current_digest=current, status=status)
        )
    counts = Counter(row["status"] for row in rows)
    return dict(
        U=counts["unchanged"],
        U_changed=counts["changed"],
        U_unknown=counts["unknown"],
        U_candidates=[r["version_id"] for r in rows if r["status"] == "unchanged"],
        U_rows=rows,
    )


def read(db, asset_id, rev, withdrawal_seq):
    # Releases under a fresh grant after restoration belong to a later period.
    sent = []
    late = 0
    for version, revision, seq in db.execute(
        """SELECT e.version,e.revision,e.seq FROM events e
           JOIN dependencies d ON d.version=e.version
           WHERE e.kind='send' AND d.asset=? AND d.grant_revision<? ORDER BY e.version""",
        (asset_id, rev),
    ):
        if seq < withdrawal_seq:
            sent.append(dict(version_id=version, sent_revision=revision))
        elif seq > withdrawal_seq:
            late += 1
    controls = _controls(_snapshots(db, asset_id, rev, withdrawal_seq))
    return dict(S=len(sent), S_rows=sent, D=late, **_replacements(db, rev), **controls)
