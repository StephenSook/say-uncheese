from hashlib import sha256

A, B = (sha256(name).hexdigest() for name in (b"portrait", b"collage"))


def draw(inputs):
    """Synthetic card bytes. Include the full input list for inspection."""
    return b"winter" + b"".join(bytes.fromhex(asset) for asset in inputs)


def ready(ledger, inputs=(A,), card="family"):
    version = ledger.queue(card, inputs, ledger.revision)
    ledger.render(version, draw)
    ledger.collect(version)
    return version


def rows(ledger, sql, *args):
    return ledger.db.execute(sql, args).fetchall()
