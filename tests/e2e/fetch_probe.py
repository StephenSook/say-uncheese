"""Runs inside the sandbox. Prints one line per URL: STATUS <code> or ERROR <reason>."""

import sys
import urllib.error
import urllib.request

for url in sys.argv[1:]:
    req = urllib.request.Request(url, headers={"User-Agent": "say-uncheese-smoke"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            print(url, "STATUS", resp.status)
    except urllib.error.HTTPError as err:
        print(url, "STATUS", err.code)
    except Exception as err:  # noqa: BLE001 - every failure is a reported result here
        print(url, "ERROR", type(err).__name__, str(err)[:120])
