"""Exercise the live probe with a local upstream double and a stubbed remote job."""

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from services.broker.openclaw_profile import ollama_route
from services.model_proxy import ModelProxy

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy/run_model_payload.sh"


@pytest.mark.parametrize(("status", "valid"), [(200, True), (503, False), (200, False)])
def test_payload_run(tmp_path, monkeypatch, status, valid):
    from tests.live import test_model_payload as payload

    settings = SimpleNamespace(model_route=ollama_route(), build_id="current")
    upstream = Mock()
    response = upstream.return_value.getresponse.return_value
    response.status = status
    response.reason = "OK"
    response.getheaders.return_value = []
    chat = b'{"choices":[{"message":{"content":"private reply"}}]}'
    response.read1.side_effect = [chat if valid else b"<html>unavailable</html>", b""]
    make = ModelProxy.__init__

    def init(self, *args, **kwargs):
        make(self, *args, **kwargs, connection_factory=upstream)

    monkeypatch.setattr(ModelProxy, "__init__", init)
    if not valid:
        with pytest.raises(AssertionError):
            payload.exercise(settings, tmp_path)
        return
    report = payload.exercise(settings, tmp_path)
    upstream.assert_called_once()
    assert "private reply" not in json.dumps(report)
    assert [row["verdict"] for row in report] == [
        "pass",
        "image",
        "base64",
        "hex",
        "picture_digest",
    ]
    assert [row["upstream_calls"] for row in report] == [1, 0, 0, 0, 0]
    assert all(row["build_id"] == "current" for row in report)


@pytest.mark.parametrize("release", ["different", "matched"])
def test_remote_payload_job(tmp_path, release):
    script = SCRIPT.read_text()
    job = script.split("<<'JOB'\n", 1)[1].split("\nJOB\n", 1)[0]
    assert "systemctl" not in job and "ready-room" not in job
    assert "evidence/model-payload/" in script and "--tunnel-through-iap" in script
    app = tmp_path / "app"
    app.mkdir()
    (app / "deploy").symlink_to(ROOT / "deploy")
    stage = tmp_path / "stage"
    calls = tmp_path / "calls"
    stubs = r"""
SUDO_USER=caller
fingerprint() { echo "$release"; }
sudo() { [[ $1 == -u && $2 == caller ]] || exit 61; shift 2; "$@"; }
systemd-run() {
    echo "$*" > "$scratch/calls"
    echo '[{"verdict":"pass"}]'
}
"""
    result = subprocess.run(
        ["bash", "-s", "--", str(stage), "matched"],
        input=f'scratch="{tmp_path}"\nrelease={release}\n'
        + stubs
        + job.replace("/opt/say-uncheese", str(tmp_path)),
        capture_output=True,
        text=True,
    )
    if release != "matched":
        assert result.returncode != 0 and not calls.exists()
        return
    assert result.returncode == 0, result.stderr
    command = calls.read_text()
    for line in (ROOT / "deploy/systemd/say-uncheese-worker.service").read_text().splitlines():
        if line.startswith(("User=", "Group=", "LoadCredential=", "EnvironmentFile=")):
            assert "--property=" + line in command
    assert "SAY_UNCHEESE_LIVE=1" in command and "tests.live.test_model_payload" in command
    assert stage.stat().st_mode & 0o077 == 0
    assert json.loads((stage / "payload.json").read_text()) == [{"verdict": "pass"}]


def test_payload_uses_worker_settings(monkeypatch):
    from services.worker import __main__ as worker
    from services.workshop.live import LiveSettings
    from tests.live import test_model_payload as payload

    credentials = Mock()
    settings = Mock()
    monkeypatch.setattr(worker, "load_credentials", credentials)
    monkeypatch.setattr(worker, "build_service", Mock(side_effect=AssertionError))
    monkeypatch.setattr(LiveSettings, "from_env", settings)
    monkeypatch.setenv("SAY_UNCHEESE_LIVE", "1")
    assert payload.live_settings() is settings.return_value
    credentials.assert_called_once()


@pytest.mark.parametrize("bad_copy", [False, True])
def test_payload_copy_checks_upstream_attempts(tmp_path, bad_copy):
    script = tmp_path / "deploy" / SCRIPT.name
    script.parent.mkdir()
    script.write_bytes(SCRIPT.read_bytes())
    rows = [
        dict(
            build_id="fixture",
            method="POST",
            path="/chat/completions",
            verdict=rule,
            upstream_calls=0,
            tries=[],
        )
        for rule in ("pass", "image", "base64", "hex", "picture_digest")
    ]
    rows[0].update(upstream_calls=1, tries=[dict(model="test", status=200)])
    if bad_copy:
        rows[-1]["tries"] = rows[0]["tries"]
    (tmp_path / "copy").write_text(json.dumps(rows))
    commands = {
        "git": r"""
case "$1" in
    status) exit 0 ;;
    rev-parse) echo fixture ;;
    ls-files) printf 'deploy/run_model_payload.sh\0' ;;
    *) exit 80 ;;
esac
""",
        "gcloud": r"""
[[ "$*" == *--tunnel-through-iap* ]] || exit 81
if [[ "$2" == scp ]]; then
    cp copy "${@: -1}"
elif [[ "$*" == *flock* ]]; then
    bash -n
fi
""",
    }
    for name, body in commands.items():
        stub = tmp_path / name
        stub.write_text("#!/usr/bin/env bash\n" + body)
        stub.chmod(0o700)
    run = subprocess.run(
        ["bash", "-c", 'PATH="$PWD:$PATH" bash deploy/run_model_payload.sh fixture'],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert run.returncode == int(bad_copy), run.stderr
    (folder,) = (tmp_path / "evidence/model-payload").iterdir()
    assert json.loads((folder / "payload.json").read_text()) == rows
