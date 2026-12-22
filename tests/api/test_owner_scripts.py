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
