"""CI waits on a just-started local service retry every transient error, with a bound."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def curl_waits():
    for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
        for number, line in enumerate(path.read_text().splitlines(), 1):
            local = "127.0.0.1" in line or "localhost" in line
            if re.search(r"\bcurl\b", line) and "--retry" in line and local:
                yield path.name, number, line


def test_local_waits_retry_connection_resets():
    # openshell-live run 50992013161: a container that was still starting reset the
    # connection (curl exit 56). --retry-connrefused does not cover a reset.
    waits = list(curl_waits())
    assert waits, "no curl waits found in .github/workflows"
    for name, number, line in waits:
        assert "--retry-all-errors" in line, (name, number)
        count = re.search(r"--retry (\d+)\b", line)
        assert count and 1 <= int(count.group(1)) <= 60, (name, number)
        assert "--retry-delay" in line, (name, number)
