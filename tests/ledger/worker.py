"""Stop at a known boundary until the parent kills this process."""

import sys
from contextlib import closing

from services.ledger.ledger import Denied, Fence, Ledger
from tests.ledger.helpers import A, B, draw, rows


def pause():
    print("paused", flush=True)
    sys.stdin.read(1)
    raise RuntimeError("Parent closed the pipe without killing the worker")


def interrupt(ledger, point, version):
    ledger.render(version, draw)
    if point == "after_render":
        pause()
    ledger.collect(version)
    if point == "after_collect":
        pause()

    # The hook runs after a write, inside the original SQL statement.
    ledger.db.create_function("pause_worker", 0, pause)
    kind = {
        "inside_authorize": "authorize",
        "inside_send": "send",
        "inside_take_back": "queue",
    }.get(point)
    if kind:
        ledger.db.execute(f"""
            CREATE TEMP TRIGGER interrupt AFTER INSERT ON events
            WHEN NEW.kind='{kind}'
            BEGIN SELECT pause_worker(); END
        """)
    fence = ledger.authorize(version, ledger.revision)
    if point == "after_authorize":
        pause()
    elif point == "inside_send":
        ledger.send(version, fence)
    elif point == "inside_take_back":
        ledger.take_back(A)
    raise AssertionError("The requested interruption did not run")


def recover(ledger, old):
    (rev,) = rows(ledger, "SELECT revision FROM events WHERE kind='queue' AND version=?", old)[0]
    for operation in (
        lambda: ledger.render(old, draw),
        lambda: ledger.collect(old),
        lambda: ledger.authorize(old, ledger.revision),
        lambda: ledger.send(old, Fence(old, rev)),
    ):
        try:
            operation()
        except Denied:
            continue
        raise AssertionError("Restart revived old work")
    [job] = ledger.pending()
    assert job.replaces == old and job.stage == "render"
    new = job.version
    assert ledger.manifest(new) == (B,)
    ledger.render(new, draw)
    ledger.collect(new)
    fence = ledger.authorize(new, ledger.revision)
    assert ledger.send(new, fence, host_checked_digest=ledger.version_digest(new)) == draw((B,))
    assert ledger.sent_versions(A) == []
    assert ledger.sent_versions(B) == [new]
    print("recovered")


if __name__ == "__main__":
    path, mode, version = sys.argv[1:]
    with closing(Ledger(path)) as db:
        if mode == "recover":
            recover(db, int(version))
        else:
            interrupt(db, mode, int(version))
