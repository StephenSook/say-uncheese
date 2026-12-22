#!/usr/bin/env bash
# Use the local API only. Keep credentials and response bodies out of shell arguments.
set -euo pipefail
[[ $# == 1 ]] || exit 1
exec python3 -I -B - "$1" <<'PY'
import json
import re
import sys
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path


def post(path, token, media, body):
    headers = {"Authorization": "Bearer " + token, "Content-Type": media}
    with closing(HTTPConnection("127.0.0.1", 8080, timeout=120)) as client:
        client.request("POST", path, body, headers)
        with client.getresponse() as response:
            print("HTTP", response.status, flush=True)
            return response.status, response.read(16384)


def run():
    with Path(sys.argv[1]).open("rb") as source:
        photo = source.read(8 * 1024 * 1024 + 1)
    if len(photo) > 8 * 1024 * 1024:
        return 1
    if photo.startswith(b"\x89PNG\r\n\x1a\n"):
        media = "image/png"
    elif photo.startswith(b"\xff\xd8"):
        media = "image/jpeg"
    else:
        return 1

    owner = Path("/etc/say-uncheese/credentials/owner-token").read_text(encoding="ascii")
    status, body = post("/v1/owner/workshops", owner, "application/json", b"{}")
    if status != 201:
        return 1
    room = json.loads(body)
    wid, session = room["workshop_id"], room["token"]
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", wid) or owner in wid or session in wid:
        return 1
    print(wid, flush=True)
    status, body = post(f"/v1/workshops/{wid}/photo", session, media, photo)
    if status == 409:
        error = json.loads(body)
        reason = error.get("fix", "")
        if (error.get("error") == "owner_gate" and reason.isprintable()
                and len(reason) <= 160 and owner not in reason and session not in reason):
            print(reason)
    return 0 if status == 200 else 1


try:
    raise SystemExit(run())
except Exception:
    # A header or response parsing error may contain a credential.
    raise SystemExit(1) from None
PY
