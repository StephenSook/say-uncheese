"""Check the build and finish time of each saved run.json under a directory."""

import argparse
import json
import math
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import verify_evidence as evidence  # noqa: E402


def check(directory, sha, max_age_hours):
    def fail_walk(error):
        raise error

    now = datetime.now(UTC)
    count = 0
    for folder, _, files in directory.walk(on_error=fail_walk):
        if "run.json" not in files:
            continue
        path = folder / "run.json"
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"{path}: expected a regular file")
        try:
            run = evidence.loads(path.read_bytes())
            build = run["build"]
            finished = evidence.utc(run["finished_at"])
        except (KeyError, TypeError, ValueError, RecursionError) as error:
            raise ValueError(f"{path}: invalid run metadata ({error})") from error
        if build != sha:
            raise ValueError(f"{path}: wrong SHA, expected {sha}, got {build!r}")
        if finished > now:
            raise ValueError(f"{path}: finish time is in the future")
        if (now - finished).total_seconds() > max_age_hours * 3600:
            raise ValueError(f"{path}: too old, finished {finished.isoformat()}")
        count += 1
    if not count:
        raise ValueError(f"{directory}: no run.json records found")
    return count


def selftest():
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        evidence.example(root / "control", {}, None)
        folder = root / "sample"
        evidence.example(folder, {}, None)
        path = folder / "run.json"
        good = evidence.loads(path.read_bytes())
        old = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
        future = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
        cases = {
            "fresh": (good, None),
            "stale": (dict(good, started_at=old, finished_at=old), "too old"),
            "wrong SHA": (dict(good, build="b" * 40), "wrong SHA"),
            "future": (dict(good, finished_at=future), "in the future"),
            "invalid time": (dict(good, finished_at=""), "invalid run metadata"),
        }
        for name, (record, expected) in cases.items():
            path.write_text(json.dumps(record))
            try:
                count = check(root, good["build"], 1)
            except ValueError as error:
                if expected and expected in str(error):
                    continue
                raise
            if expected or count != 2:
                sys.exit(f"selftest failed for {name}, checked {count} records")
    print(f"check_live_records: {len(cases)} selftests passed")


def main():
    if sys.argv[1:] == ["--selftest"]:
        return selftest()
    parser = argparse.ArgumentParser(description=__doc__, epilog="Run --selftest on its own.")
    parser.add_argument("directory", type=Path)
    parser.add_argument("--sha", required=True, type=evidence.build_sha)
    parser.add_argument("--max-age-hours", required=True, type=float)
    args = parser.parse_args()
    if not math.isfinite(args.max_age_hours) or args.max_age_hours < 0:
        parser.error("--max-age-hours must be finite and nonnegative")
    try:
        count = check(args.directory, args.sha, args.max_age_hours)
    except (OSError, ValueError) as error:
        sys.exit(f"check_live_records: {error}")
    print(f"check_live_records: records checked: {count}")


if __name__ == "__main__":
    main()
