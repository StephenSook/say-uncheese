"""Keep each asset's network rules in the ledger's consent transaction."""

from collections.abc import Mapping


def add(db, asset_id, revision, rules):
    """Accept a single rule mapping or an iterable of rule mappings."""
    if isinstance(rules, Mapping):
        rules = (rules,)
    db.executemany(
        """INSERT INTO withdrawn_rules(asset_id,host,port,method,path,binary,withdrawal_revision)
           VALUES(:asset_id,:host,:port,:method,:path,:binary,:withdrawal_revision)
           ON CONFLICT(asset_id,host,port,method,path,binary) DO NOTHING""",
        (dict(rule, asset_id=asset_id, withdrawal_revision=revision) for rule in rules),
    )


def remove(db, asset_id):
    db.execute("DELETE FROM withdrawn_rules WHERE asset_id=?", (asset_id,))


def list_withdrawn(db):
    cursor = db.execute(
        """SELECT asset_id,host,port,method,path,binary,withdrawal_revision FROM withdrawn_rules
           ORDER BY withdrawal_revision,host,port,method,path,binary"""
    )
    fields = [column[0] for column in cursor.description]
    return [dict(zip(fields, row, strict=True)) for row in cursor]
