"""Assign whole test files using the last unsharded pytest run."""

import hashlib
import re

# test_ported_case_count inspects request.session.items across these files.
GUARD_CHECK = "tests/guard/test_collection.py"
GUARD_CASES = {"tests/guard/test_guard.py", "tests/guard/test_v3.py", "tests/guard/test_ledger.py"}


def parse_shard(value):
    if re.fullmatch(r"[1-9][0-9]*/[1-9][0-9]*", value):
        index, count = map(int, value.split("/"))
        if index <= count:
            return index, count
    raise ValueError("SAY_UNCHEESE_TEST_SHARD must be i/N with 1 <= i <= N")


def assign(paths, seconds, count):
    """Put the slowest files first, breaking ties by path and then shard number."""
    files = set(paths)
    together = files & GUARD_CASES if GUARD_CHECK in files else set()
    if together:
        files -= together
        group = sorted(together | {GUARD_CHECK})
        if any(p in seconds for p in group):
            seconds = {**seconds, GUARD_CHECK: sum(seconds.get(p, 0) for p in group)}

    loads = [0.0] * min(count, len(files))
    owners = {}
    for path in sorted(files & seconds.keys(), key=lambda p: (-seconds[p], p)):
        slot = loads.index(min(loads))
        owners[path] = slot + 1
        loads[slot] += seconds[path]
    for path in files - seconds.keys():
        owners[path] = int(hashlib.sha256(path.encode()).hexdigest(), 16) % count + 1
    for path in together:
        owners[path] = owners[GUARD_CHECK]
    return owners
