"""Fail when docs/LIMITS.md misses a service, leaves a cell empty or acts too late.

The live site must work until the winners are named on January 7, 2027. Every outside
service on the visitor's path needs a row that says what its limit is, what stops when
the limit is reached, and a fix-by date on or before that day. A row with no date must
say "None needed:" and give the reason.
"""

import argparse
import re
import sys
import tempfile
from datetime import date
from pathlib import Path

TABLE = Path(__file__).resolve().parent.parent / "docs" / "LIMITS.md"
LAST_DAY = date(2027, 1, 7)
COLUMNS = ("Service", "Used for", "Limit through Jan 7", "What stops", "Fix-by", "How I check")
REQUIRED = (
    "Google Cloud",
    "Requesty",
    "Vercel",
    "Netlify",
    "sslip.io",
    "Let's Encrypt",
    "GitHub Actions",
)
NONE_NEEDED = "None needed:"


def cells(line):
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def read_rows(text):
    lines = [line for line in text.splitlines() if line.lstrip().startswith("|")]
    if len(lines) < 3:
        return None, []
    return cells(lines[0]), [cells(line) for line in lines[2:]]


def problems(text):
    header, rows = read_rows(text)
    if header is None:
        return ["no table found"]
    if tuple(header) != COLUMNS:
        return [f"header is {header}, want {list(COLUMNS)}"]
    found = []
    for number, row in enumerate(rows, start=1):
        if len(row) != len(COLUMNS):
            found.append(f"row {number} has {len(row)} cells, want {len(COLUMNS)}")
            continue
        name = row[0] or f"row {number}"
        for column, value in zip(COLUMNS, row, strict=True):
            if not value:
                found.append(f"{name}: '{column}' is empty")
        fix_by = row[4]
        if fix_by.startswith(NONE_NEEDED):
            if not fix_by[len(NONE_NEEDED) :].strip():
                found.append(f"{name}: 'None needed:' gives no reason")
        elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", fix_by):
            if date.fromisoformat(fix_by) > LAST_DAY:
                found.append(f"{name}: fix-by {fix_by} is after {LAST_DAY}")
        elif fix_by:
            found.append(f"{name}: fix-by '{fix_by}' is not a date or 'None needed: <reason>'")
    services = " ".join(row[0].lower() for row in rows if row)
    for service in REQUIRED:
        if service.lower() not in services:
            found.append(f"{service}: no row")
    return found


def mutate(text, service, change):
    """Change one parsed row of the table, so a planted fault does not depend on cell values."""
    lines = text.splitlines()
    rows = [i for i, line in enumerate(lines) if line.lstrip().startswith("|")][2:]
    index = next(i for i in rows if service.lower() in cells(lines[i])[0].lower())
    row = change(cells(lines[index]))
    if row is None:
        del lines[index]
    else:
        lines[index] = "| " + " | ".join(row) + " |"
    return "\n".join(lines) + "\n"


def with_cell(column, value):
    def change(row):
        row[COLUMNS.index(column)] = value
        return row

    return change


def selftest():
    good = TABLE.read_text(encoding="utf-8")
    late = date.fromordinal(LAST_DAY.toordinal() + 2).isoformat()
    cases = {
        "a missing service": mutate(good, REQUIRED[0], lambda row: None),
        "a missing certificate row": mutate(good, "Let's Encrypt", lambda row: None),
        "an empty cell": mutate(good, REQUIRED[0], with_cell("Used for", "")),
        "a late fix-by date": mutate(good, REQUIRED[0], with_cell("Fix-by", late)),
        "a reason left out": mutate(good, REQUIRED[0], with_cell("Fix-by", NONE_NEEDED)),
        "no table": "# Service limits\n",
    }
    failed = []
    if problems(good):
        failed.append("the real table should pass")
    for label, text in cases.items():
        if text == good:
            failed.append(f"the {label} case did not change the table")
        elif not problems(text):
            failed.append(f"{label} should fail")
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "LIMITS.md"
        path.write_text(cases["a missing service"], encoding="utf-8")
        if not problems(path.read_text(encoding="utf-8")):
            failed.append("a table read back from disk should fail")
    for line in failed:
        print("selftest FAIL:", line)
    print(f"check_limits_table selftest: {len(cases)} planted faults, {len(failed)} problems")
    return 1 if failed else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selftest", action="store_true")
    parser.add_argument("--table", type=Path, default=TABLE)
    args = parser.parse_args(argv)
    if args.selftest:
        return selftest()
    found = problems(args.table.read_text(encoding="utf-8"))
    for line in found:
        print("check_limits_table:", line)
    _, rows = read_rows(args.table.read_text(encoding="utf-8"))
    print(f"check_limits_table: {len(rows)} services, {len(found)} problems")
    return 1 if found or not rows else 0


if __name__ == "__main__":
    sys.exit(main())
