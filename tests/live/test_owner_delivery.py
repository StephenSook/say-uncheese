"""Manual server check. One send followed by an independent early withdrawal."""

import json
import os
import re
import sys
import time
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path


def check_result(events, receipt, *, early):
    releases = [row for row in events if row["name"] == "card.released"]
    facts = [row["data"] for row in events if row["name"] == "owner.telegram"]
    if early:
        assert not releases
        assert not facts or (len(facts) == 1 and facts[0]["state"] == "send_cancelled")
    else:
        assert len(releases) == 1
        assert facts == [{"state": "transport_accepted", "delivery_unconfirmed": True}]
    assert receipt.get("telegram") == (facts[0] if facts else None)


def _request(path, token, body=None, media="application/json", *, create=False):
    headers = {"Authorization": "Bearer " + token, "Content-Type": media}
    deadline = time.monotonic() + 2100
    for _ in range(100):
        with closing(HTTPConnection("127.0.0.1", 8080, timeout=900)) as client:
            client.request("GET" if body is None else "POST", path, body, headers)
            with client.getresponse() as response:
                data = response.read()
                if response.status == (201 if create else 200):
                    if "/events?" in path:
                        return [json.loads(line) for line in data.splitlines()]
                    return json.loads(data)
                # A single-slot server may still be retiring the first workshop.
                delay = int(response.getheader("Retry-After", "2"))
                if not (
                    create
                    and response.status == 503
                    and response.getheader("X-Workshop-Reason") in {"idle", "cleanup", "starting"}
                    and 0 < delay <= deadline - time.monotonic()
                ):
                    raise RuntimeError("Unexpected API response.")
        time.sleep(delay)
    raise TimeoutError


def _workshop(owner, photo, media, *, early):
    room = _request("/v1/owner/workshops", owner, b"{}", create=True)
    wid, session = room["workshop_id"], room["token"]
    if not re.fullmatch("[A-Za-z0-9_-]{16,64}", wid):
        raise ValueError
    base = "/v1/workshops/" + wid
    _request(base + "/photo", session, photo, media)
    _request(base + "/grant", session, b"{}")
    events = []
    try:
        for _ in range(180):
            after = events[-1]["seq"] if events else 0
            rows = _request(base + f"/events?after={after}&wait=5", session)
            events.extend(rows)
            if early and any(row["name"] == "access.requested" for row in rows):
                break
            if any(row["name"] == "owner.telegram" for row in rows):
                if early or not any(row["name"] == "card.released" for row in events):
                    raise AssertionError
                break
            for row in rows:
                if row["name"] == "access.requested":
                    body = json.dumps({"request": row["data"]["request"]}).encode()
                    _request(base + "/approve", session, body)
        else:
            raise TimeoutError
    finally:
        result = _request(base + "/takeback", session, b"{}")
    assert result["status"] in ("complete", "already_taken_back")
    events = _request(base + "/events?wait=0", session)
    receipt = _request(base + "/receipt", session)
    check_result(events, receipt, early=early)


def exercise(owner, path):
    if not __debug__ or not re.fullmatch("[A-Za-z0-9_-]+", owner):
        raise ValueError
    with Path(path).open("rb") as source:
        photo = source.read(8 * 1024 * 1024 + 1)
    if len(photo) > 8 * 1024 * 1024 or not photo.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8")):
        raise ValueError
    media = "image/png" if photo.startswith(b"\x89PNG") else "image/jpeg"
    for early in (False, True):
        _workshop(owner, photo, media, early=early)


if __name__ == "__main__":
    # The server has no pytest dependency. The root script supplies the bearer on stdin.
    try:
        exercise(sys.stdin.read(256), sys.argv[1])
    except Exception:
        raise SystemExit(
            "Owner delivery check failed. Check Telegram before any new run."
        ) from None
    print("One card accepted by the transport. Early take-back passed.")
else:
    import pytest

    pytestmark = pytest.mark.live

    def test_owner_delivery():
        if os.environ.get("SAY_UNCHEESE_OWNER_DELIVERY") != "1":
            pytest.fail("Manual server test only. Use deploy/run_owner_delivery.sh PATH.")
        try:
            exercise(
                Path("/etc/say-uncheese/credentials/owner-token").read_text(encoding="ascii"),
                os.environ["SAY_UNCHEESE_PICTURE_FILE"],
            )
        except Exception:
            pytest.fail(
                "Owner delivery check failed. Check Telegram before any new run.", pytrace=False
            )
