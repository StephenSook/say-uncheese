"""Run the operator scripts with temporary credentials and no network."""

import json
import os
import re
import secrets
import subprocess
import sys
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import pytest

from tests.api.test_images import PNG
from tests.api.test_owner import jpeg
from tests.live import test_owner_delivery as manual

CREDENTIALS = "/etc/say-uncheese/credentials"


def program(name, folder):
    path = Path("deploy") / name
    subprocess.run(["bash", "-n", path], check=True)
    text = path.read_text()
    assert "python3 -I -B" in text and CREDENTIALS in text
    source = text.split("<<'PY'\n")[1].split("\nPY\n")[0]
    return compile(source.replace(CREDENTIALS, str(folder)), name, "exec")


def test_owner_token_rotation(tmp_path, capsys):
    folder = tmp_path / "credentials"
    script = program("owner_token.sh", folder)
    previous = None
    with patch.object(os, "geteuid", return_value=0), patch.object(os, "fchown") as chown:
        for _ in range(2):
            exec(script, {"__name__": "__main__"})
            assert capsys.readouterr() == ("owner token written\n", "")
            raw = folder / "owner-token"
            digest = folder / "owner-token.sha256"
            assert {p.name for p in folder.iterdir()} == {raw.name, digest.name}
            assert all(p.stat().st_mode & 0o777 == 0o600 for p in [raw, digest])
            token = raw.read_bytes()
            if not token or token == previous or digest.read_text() != sha256(token).hexdigest():
                pytest.fail("Token rotation or digest failed.")
            previous = token
    assert chown.call_count == 4 and all(c.args[1:] == (0, 0) for c in chown.call_args_list)


@pytest.mark.parametrize("oversize", [False, True])
def test_owner_scripts_reject_before_http(tmp_path, oversize):
    source = tmp_path / "photo"
    source.write_bytes(PNG.ljust(8 * 1024 * 1024 + 1, b"x") if oversize else b"bad header")
    (tmp_path / "owner-token").write_text("owner")
    script = program("run_owner.sh", tmp_path)
    with (
        patch("http.client.HTTPConnection") as connect,
        patch.object(sys, "argv", ["-", str(source)]),
    ):
        with pytest.raises(SystemExit) as exc:
            exec(script, {"__name__": "__main__"})
        assert exc.value.code == 1
        connect.assert_not_called()
    with patch.object(manual, "_request") as request:
        with pytest.raises(ValueError):
            manual.exercise("owner", source)
        request.assert_not_called()


@pytest.mark.parametrize("media", ["image/png", "image/jpeg"])
def test_delivery_uploads_both_rooms_and_approves_in_order(tmp_path, media):
    photo = PNG if media == "image/png" else jpeg()
    source = tmp_path / "photo"
    source.write_bytes(photo)
    rooms = [{"workshop_id": key * 16, "token": key} for key in ("a", "b")]
    requests = [
        {"name": "access.requested", "seq": i, "data": {"request": key}}
        for i, key in enumerate(("one", "two", "three"), 1)
    ]
    fact = {"state": "transport_accepted", "delivery_unconfirmed": True}
    sent = [{"name": "card.released"}, {"name": "owner.telegram", "data": fact}]
    batches = iter([requests[:2], requests[2:], sent])
    received, approved, uploads = [], [], []
    opened = iter(rooms)

    def request(path, token, body=None, content_type=None, *, create=False):
        if create:
            return next(opened)
        early = token == rooms[1]["token"]
        if path.endswith("/photo"):
            uploads.append((path, token, body, content_type))
        elif path.endswith("/approve"):
            assert not early
            approved.append(json.loads(body)["request"])
        elif path.endswith("/events?wait=0"):
            return requests[:1] if early else requests + sent
        elif "/events?" in path:
            if early:
                return requests[:1]
            assert approved == received
            batch = next(batches)
            received.extend(r["data"]["request"] for r in batch if r["name"] == "access.requested")
            return batch
        elif path.endswith("/takeback"):
            return {"status": "complete"}
        elif path.endswith("/receipt"):
            return {} if early else {"telegram": fact}

    with patch.object(manual, "_request", request):
        manual.exercise("owner", source)
    assert uploads == [
        (f"/v1/workshops/{room['workshop_id']}/photo", room["token"], photo, media)
        for room in rooms
    ]
    assert approved == received == [row["data"]["request"] for row in requests]


def test_delivery_takes_back_on_event_error():
    room = {"workshop_id": "a" * 16, "token": "session"}
    replies = [room, {}, {}, OSError("events"), {"status": "complete"}]
    with patch.object(manual, "_request", side_effect=replies) as request:
        with pytest.raises(OSError, match="events"):
            manual._workshop("owner", PNG, "image/png", early=False)
    calls = [call.args for call in request.call_args_list]
    assert "/events?" in calls[3][0]
    assert [args for args in calls if args[0].endswith("/takeback")] == [
        (f"/v1/workshops/{room['workshop_id']}/takeback", "session", b"{}")
    ]


@pytest.mark.parametrize("status", [200, 409, 404])
def test_run_owner(tmp_path, capsys, status):
    owner, session = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    wid = secrets.token_urlsafe(16)
    (tmp_path / "owner-token").write_text(owner)
    source = tmp_path / "image without extension"
    source.write_bytes(PNG)
    script = program("run_owner.sh", tmp_path)
    reason = "This workshop has no checked model chat yet."
    calls = []

    class Local:
        def __init__(self, host, port, **kwargs):
            assert (host, port) == ("127.0.0.1", 8080)

        def request(self, method, path, body, headers):
            calls.append(path)
            assert method == "POST"
            expected = owner if len(calls) == 1 else session
            if headers.get("Authorization") != "Bearer " + expected:
                pytest.fail("Wrong authorization.")
            if len(calls) == 2:
                assert body == PNG and headers["Content-Type"] == "image/png"

        def getresponse(self):
            opening = len(calls) == 1
            code = 201 if opening and status != 404 else status
            data = {"workshop_id": wid, "token": session}
            if code == 409:
                data = {"error": "owner_gate", "fix": reason}
            response = BytesIO(json.dumps(data).encode())
            response.status = code
            return response

        def close(self):
            pass

    with patch("http.client.HTTPConnection", Local), patch.object(sys, "argv", ["-", str(source)]):
        with pytest.raises(SystemExit) as exc:
            exec(script, {"__name__": "__main__"})
        assert exc.value.code == (0 if status == 200 else 1)
    out, err = capsys.readouterr()
    if owner in out + err or session in out + err:
        pytest.fail("A token reached script output.")
    assert not err and source.read_bytes() == PNG
    assert calls == ["/v1/owner/workshops"] + (
        [] if status == 404 else [f"/v1/workshops/{wid}/photo"]
    )
    assert re.findall(r"HTTP (\d+)", out) == (["404"] if status == 404 else ["201", str(status)])
    assert (wid in out) == (status != 404)
    assert (reason in out) == (status == 409)
