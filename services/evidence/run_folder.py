"""Save one withdrawal and the scenario's attempt history in a new folder."""

import ctypes
import json
import os
import shutil
import sys
from hashlib import sha256
from pathlib import Path
from tempfile import mkdtemp

from .receipts import build_chain


def _line(value):
    return (json.dumps(value, ensure_ascii=False, allow_nan=False) + "\n").encode()


def _publish(source, target):
    """Refuse even an empty destination created during the write."""
    if os.name == "nt":
        source.rename(target)
        return
    # Ordinary POSIX rename can replace an empty directory. Ask the kernel
    # to check and rename in one operation, or fail on unsupported systems.
    libc = ctypes.CDLL(None, use_errno=True)
    old, new = os.fsencode(source), os.fsencode(target)
    if sys.platform == "darwin":
        rename_excl = 0x4
        result = libc.renamex_np(old, new, rename_excl)
    elif sys.platform == "linux" and hasattr(libc, "renameat2"):
        at_fdcwd, rename_noreplace = -100, 1
        result = libc.renameat2(at_fdcwd, old, at_fdcwd, new, rename_noreplace)
    else:
        raise OSError("Exclusive directory rename unavailable")
    if result:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), target)


def write_run(
    folder,
    *,
    build,
    scenario,
    started_at,
    finished_at,
    complete,
    records,
    receipt,
    controls,
    attempts,
    inputs,
):
    """Use the folder name as the run ID. Pass input hashes saved at run time."""
    folder = Path(folder)
    chain = build_chain(records)
    if not chain:
        raise ValueError("Cannot save an empty chain")
    data = {
        "records.json": _line(chain),
        "HEAD": (chain[-1]["hash"] + "\n").encode(),
        "receipt.json": _line(receipt),
        "controls.json": _line(controls),
        "attempts.jsonl": b"".join(_line(attempt) for attempt in attempts),
    }
    manifest = dict(
        schema="say-uncheese/run/v1",
        run_id=folder.name,
        build=build,
        scenario=scenario,
        started_at=started_at,
        finished_at=finished_at,
        complete=complete,
        inputs=inputs,
        files={name: sha256(body).hexdigest() for name, body in data.items()},
    )
    data["run.json"] = _line(manifest)
    folder.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(mkdtemp(dir=folder.parent, prefix=".run-"))
    try:
        for name, body in data.items():
            with (staging / name).open("xb") as out:
                out.write(body)
        _publish(staging, folder)
    except BaseException:
        shutil.rmtree(staging)
        raise
