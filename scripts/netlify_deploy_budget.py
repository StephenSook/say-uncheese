"""Count ready production deploys for one UTC calendar month."""

import argparse
import json
import sys
from datetime import UTC, datetime


def count_ready(rows, month):
    if not isinstance(rows, list):
        raise ValueError("expected a deploy list")
    count = 0
    for row in rows:
        if not isinstance(row, dict) or not all(
            isinstance(row.get(k), str) and row[k] for k in ("context", "state", "created_at")
        ):
            raise ValueError("incomplete deploy")
        created = datetime.fromisoformat(row["created_at"])
        if created.tzinfo is None:
            raise ValueError("missing time zone")
        if row["context"] == "production" and row["state"] == "ready":
            count += created.astimezone(UTC).strftime("%Y-%m") == month
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--month", required=True, help="UTC month, YYYY-MM")
    parser.add_argument("--cap", type=int, required=True)
    args = parser.parse_args()
    try:
        if args.cap <= 0 or datetime.strptime(args.month, "%Y-%m").strftime("%Y-%m") != args.month:
            raise ValueError
        count = count_ready(json.load(sys.stdin), args.month)
    except ValueError:
        parser.error("invalid month, cap or deploy list")
    print(count)
    return int(count >= args.cap)


if __name__ == "__main__":
    sys.exit(main())
