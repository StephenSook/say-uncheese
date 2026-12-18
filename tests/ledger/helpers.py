import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path

A, B = (sha256(name).hexdigest() for name in (b"portrait", b"collage"))


def draw(inputs):
    """Synthetic card bytes. Include the full input list for inspection."""
    return b"winter" + b"".join(bytes.fromhex(asset) for asset in inputs)


def verify_draw(recipe, staged):
    """Stand in for the host renderer in synthetic ledger tests."""
    assert recipe == {"template": "clean"}
    return staged


def ready(ledger, inputs=(A,), card="family"):
    version = ledger.queue(card, inputs, ledger.revision)
    ledger.render(version, draw)
    ledger.collect(version)
    return version


def rows(ledger, sql, *args):
    return ledger.db.execute(sql, args).fetchall()


def legacy_workshop(path):
    """Build a pre-protocol file with a positive verdict using only the old schema."""
    path.touch(mode=0o600)
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(Path(__file__).with_name("legacy_schema.sql").read_text())
        db.execute("INSERT INTO versions(id,card,state) VALUES(1,'family','superseded')")
        db.execute(
            """INSERT INTO versions(id,card,replaces,withdrawal_revision,state,digest,release_check)
               VALUES(2,'family',1,2,'sent',?,1)""",
            (sha256(draw([])).hexdigest(),),
        )
        db.execute("INSERT INTO dependencies VALUES(1,?,1)", (A,))
        db.executemany(
            "INSERT INTO events(revision,kind,asset,version) VALUES(?,?,?,?)",
            [
                (1, "grant", A, None),
                (1, "queue", None, 1),
                (2, "withdraw", A, None),
                (2, "supersede", None, 1),
                (2, "queue", None, 2),
                (2, "render", None, 2),
                (2, "collect", None, 2),
                (2, "authorize", None, 2),
                (2, "send", None, 2),
            ],
        )


def legacy_send(ledger, version):
    """Recreate a replacement sent before the ledger recorded checks atomically."""
    ledger.authorize(version, ledger.revision)
    ledger.db.execute("UPDATE versions SET state='sent',candidate=NULL WHERE id=?", (version,))
    ledger.db.execute(
        "INSERT INTO events(version,kind,revision) VALUES(?,'send',?)", (version, ledger.revision)
    )
