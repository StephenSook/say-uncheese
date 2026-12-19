"""Count ready production deploys for one UTC calendar month."""

import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime
from itertools import count


def created_month(row):
    if not isinstance(row, dict) or not all(
        isinstance(row.get(k), str) and row[k] for k in ("context", "state", "created_at")
    ):
        raise ValueError("incomplete deploy")
    created = datetime.fromisoformat(row["created_at"])
    if created.tzinfo is None:
        raise ValueError("missing time zone")
    return created.astimezone(UTC).strftime("%Y-%m")


def site_deploys(site_id, month):
    rows = []
    for page in count(1):
        data = json.dumps({"site_id": site_id, "page": page, "per_page": 100})
        result = subprocess.run(
            ["netlify", "api", "listSiteDeploys", "--data", data], capture_output=True
        )
        if result.returncode:
            sys.exit(f"Netlify deploy page {page} failed")
        batch = json.loads(result.stdout)
        if not isinstance(batch, list) or len(batch) > 100:
            raise ValueError("invalid deploy page")
        rows.extend(batch)
        if len(batch) < 100 or any(created_month(row) < month for row in batch):
            return rows


def count_ready(rows, month):
    if not isinstance(rows, list):
        raise ValueError("expected a deploy list")
    return sum(
        created_month(row) == month and row["context"] == "production" and row["state"] == "ready"
        for row in rows
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--month", required=True, help="UTC month, YYYY-MM")
    parser.add_argument("--cap", type=int, required=True)
    parser.add_argument("--site-id", help="Read pages from Netlify instead of stdin")
    args = parser.parse_args()
    try:
        if args.cap <= 0 or datetime.strptime(args.month, "%Y-%m").strftime("%Y-%m") != args.month:
            raise ValueError
        rows = site_deploys(args.site_id, args.month) if args.site_id else json.load(sys.stdin)
        count = count_ready(rows, args.month)
    except ValueError:
        parser.error("invalid month, cap or deploy list")
    print(count)
    return int(count >= args.cap)


if __name__ == "__main__":
    sys.exit(main())
