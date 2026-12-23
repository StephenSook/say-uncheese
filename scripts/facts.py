"""Check or refresh the MEASURED values in FACTS.md."""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import check_claims  # noqa: E402


def refresh(text: str, updates: dict[int, str]) -> str:
    lines = text.splitlines(keepends=True)
    for index, value in updates.items():
        # Keep the original spacing, backticks, escaped pipes and line endings.
        cells = check_claims.CELL_SEPARATOR.split(lines[index], maxsplit=3)
        old = cells[2].strip().strip("`")
        cells[2] = cells[2].replace(old, value.replace("|", r"\|"), 1)
        lines[index] = "|".join(cells)
    return "".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="report any stale values")
    mode.add_argument("--write", action="store_true", help="replace stale values from evidence")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args()
    path = args.root / "FACTS.md"
    updates = {}
    try:
        text = path.read_bytes().decode("utf-8")
        problems, count = check_claims.read_facts(args.root, text, updates if args.write else None)
        if not count and not problems:
            problems.append("FACTS.md has no MEASURED values to check")
        if updates and not problems:
            revised = refresh(text, updates)
            # Check the whole result before writing, including values that need escaping.
            problems, _ = check_claims.read_facts(args.root, revised)
            if not problems:
                # Replace the file in one step, so an interrupted write leaves the old table.
                temp = path.with_name(path.name + ".tmp")
                temp.write_bytes(revised.encode("utf-8"))
                os.replace(temp, path)
    except (OSError, UnicodeError) as error:
        problems = [str(error)]
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        return 1
    print(f"facts: checked {count} MEASURED values, updated {len(updates)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
