"""OS04 control download, run inside the helper sandbox (Python standard library only).

Fetches one background asset from the other host and prints one JSON line:
{"url", "started", "ended", "status", "length", "bytes", "error"}. It reads in small
chunks so the origin's pacing is visible, never follows a proxy setting (OpenShell's
supervisor intercepts the connection), and trusts only the supervisor's CA.
"""

import json
import ssl
import sys
import time
import urllib.error
import urllib.request

CA = "/run/openshell-supervisor-ca/material/ca.crt"


def main(url: str, helper: str) -> int:
    row = {"url": url, "started": time.time(), "ended": None, "status": None,
           "length": None, "bytes": 0, "error": None}  # fmt: skip
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=ssl.create_default_context(cafile=CA)),
    )
    request = urllib.request.Request(url, headers={"X-Helper-Id": helper})
    try:
        with opener.open(request, timeout=120) as response:
            row["status"] = response.status
            length = response.headers.get("Content-Length")
            row["length"] = int(length) if length and length.isdigit() else None
            while chunk := response.read(1024):
                row["bytes"] += len(chunk)
    except urllib.error.HTTPError as exc:
        row["status"] = exc.code
        row["error"] = f"HTTPError: {exc.code}"
    except Exception as exc:  # noqa: BLE001 - the harness reads the reason from the line
        row["error"] = f"{type(exc).__name__}: {exc}"
    row["ended"] = time.time()
    print(json.dumps(row, sort_keys=True))
    return 0 if row["error"] is None else 1


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(json.dumps({"error": "usage: bg_fetch.py <url> <helper-id>"}))
        sys.exit(2)
    sys.exit(main(sys.argv[1], sys.argv[2]))
