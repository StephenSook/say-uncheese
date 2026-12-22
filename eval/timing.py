"""Time from each withdrawal to every helper's own CONFIG:LOADED line (E4).

The runs are the take-back attempts in evidence/takeback. They pass every check of
eval/run_takeback.py first: the plan hash, the attempt order, the build and each evidence
chain. The start is the broker's takeback.committed row. Each end is OpenShell's own
CONFIG:LOADED line in one helper's sandbox log, joined to that helper's download row. Both
times come from the same machine's clock.

    python3 -I eval/timing.py --write    # after the take-back runs are saved
    python3 -I eval/timing.py --check    # the saved file matches the runs
"""

import argparse
import json
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import verify_evidence as base  # noqa: E402
from eval import run_takeback as takeback  # noqa: E402
from verify_evidence import require  # noqa: E402

OUT = ROOT / "evidence/e4/timing.json"
SCHEMA = "say-uncheese/timing/v1"


def run_times(records):
    """Return the sorted ms from the commit to each helper's load, or None without loads."""
    loads = [
        r["time_ms"]
        for r in records
        if r["layer"] == "openshell_policy" and r["event"] == "LOADED" and r["origin"] == "sandbox"
    ]
    if not loads:
        return None
    (commit,) = [
        r for r in records if r["layer"] == "broker" and r["event"] == "takeback.committed"
    ]
    start = commit["time_ms"]
    require(type(start) is int and all(type(t) is int for t in loads))
    gaps = sorted(t - start for t in loads)
    # A load before the commit cannot be this withdrawal's load.
    require(gaps[0] >= 0 and len(gaps) <= len(takeback.HELPERS))
    return gaps


def measure(root):
    result = takeback.totals(root)
    runs = []
    for folder in sorted(p for p in root.iterdir() if p.name != "summary.json"):
        log = folder / "attempts.jsonl"
        row = base.loads(log.read_bytes())
        if set(folder.iterdir()) == {log}:
            continue
        _, records, _ = takeback.checked_folder(folder, result["build"])
        gaps = run_times(records)
        if gaps is None:
            continue
        runs.append(
            dict(
                run_id=folder.name,
                case=row["case"],
                outcome=row["outcome"],
                helpers_loaded=len(gaps),
                commit_to_loaded_ms=gaps,
            )
        )
    # Count a run only when every helper's sandbox logged its load.
    every = [r["commit_to_loaded_ms"][-1] for r in runs if r["helpers_loaded"] == 3]
    summary = dict(runs=len(every))
    if every:
        summary.update(min_ms=min(every), median_ms=statistics.median(every), max_ms=max(every))
    return dict(
        schema=SCHEMA,
        build=result["build"],
        attempts=result["attempts"],
        runs=runs,
        every_helper_loaded=summary,
    )


def render(data):
    return json.dumps(data, indent=1, sort_keys=True) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--check", action="store_true")
    parser.add_argument("--root", type=Path, default=takeback.DEFAULT)
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args(argv)
    try:
        text = render(measure(args.root))
    except Exception as error:  # noqa: BLE001 - every failure is the same verdict
        print(f"Invalid or missing take-back evidence ({type(error).__name__})", file=sys.stderr)
        return 1
    if args.write:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    elif not args.out.is_file() or args.out.read_text(encoding="utf-8") != text:
        print(f"{args.out} does not match the take-back runs", file=sys.stderr)
        return 1
    print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
