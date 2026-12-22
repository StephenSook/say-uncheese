"""Check the matrix result and one selection report per runner."""

import re
import sys
from pathlib import Path


def check(result, count):
    if result != "success":
        raise SystemExit(f"Python matrix did not succeed: {result}")
    folder = Path("test-results")
    if count < 1 or len(list(folder.glob("python-shard-*.txt"))) != count:
        raise SystemExit(f"expected {count} shard reports")

    total = None
    selected = 0
    for index in range(1, count + 1):
        path = folder / f"python-shard-{index}.txt"
        text = path.read_text().strip()
        match = re.fullmatch(rf"selected=([0-9]+) total=([0-9]+) shard={index}/{count}", text)
        if not match:
            raise SystemExit(f"invalid report: {path}")
        size, reported = map(int, match.groups())
        if size == 0:
            raise SystemExit(f"shard {index} selected zero tests")
        if total is not None and reported != total:
            raise SystemExit(f"shard {index} reported {reported} tests, expected {total}")
        selected += size
        total = reported
        print(text)
    if selected != total:
        raise SystemExit(f"shards selected {selected} tests, expected {total}")
    print(f"{count} shards selected all {total} tests")


if __name__ == "__main__":
    check(sys.argv[1], int(sys.argv[2]))
