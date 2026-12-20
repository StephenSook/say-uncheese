"""Exercise the skill without a gateway or a worker installation."""

import json
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

from services.renderer_py.render import TEMPLATES

SKILL = Path(__file__).resolve().parents[2] / "openclaw/skills/make-card"
SCRIPT = SKILL / "make_card.py"
ARGS = ["--job", "job-1", "--recipe", "foil-v1"]
WORDS = {
    "CARD_READY": 0,
    "BAD_INPUT": 2,
    "SEAL_FAILED": 3,
    "CONFIG_UNSAFE": 4,
    "NO_PLAN": 5,
    "NO_ACCESS": 6,
    "PICTURE_GONE": 7,
    "CUT": 8,
    "PICTURE_FAILED": 9,
    "INTAKE_REFUSED": 10,
    "INTAKE_FAILED": 11,
}


@pytest.fixture
def main():
    return runpy.run_path(str(SCRIPT))["main"]


@pytest.mark.parametrize("option", ["--url", "--picture", "--path", "--host", "--other", "-x"])
def test_reject_options_by_name(option):
    result = subprocess.run(
        [sys.executable, "-B", SCRIPT, *ARGS, option, "https://example.invalid"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 2
    assert option in result.stderr
    assert "--job" in result.stderr and "--recipe" in result.stderr
    assert "example.invalid" not in result.stderr


@pytest.mark.parametrize(
    ("args", "field"),
    [
        ([], "--job"),
        (ARGS[:2], "--recipe"),
        (ARGS + ARGS[:2], "--job"),
        (["--job", "--host=x", *ARGS[2:]], "--host"),
        (["--job", "ab", *ARGS[2:]], "--job"),
        (["--job", "a" * 64, *ARGS[2:]], "--job"),
        (["--job", "A-b", *ARGS[2:]], "--job"),
        (["--job", "-ab", *ARGS[2:]], "--job"),
        (["--job", "job\n", *ARGS[2:]], "--job"),
        ([*ARGS[:3], "foil-v2"], "--recipe"),
        ([*ARGS[:3], "foil-v1; echo bad"], "--recipe"),
    ],
)
def test_bad_input(main, capsys, monkeypatch, args, field):
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("worker called"))
    assert main(args) == 2
    assert field in capsys.readouterr().err


def test_command_text_stays_data(main, tmp_path, capsys):
    marker = tmp_path / "unexpected"
    assert main(["--job", f"job$(touch {marker})", *ARGS[2:]]) == 2
    assert not marker.exists()
    assert "touch" not in capsys.readouterr().err


@pytest.mark.parametrize(("word", "code"), WORDS.items())
def test_worker_argv_and_status(main, monkeypatch, tmp_path, capsys, word, code):
    worker = tmp_path / "stub worker"
    record = tmp_path / "args"
    worker.write_text(
        f"#!{sys.executable} -B\n"
        "import json, sys, pathlib\n"
        f"pathlib.Path({str(record)!r}).write_text(json.dumps(sys.argv))\n"
        f"print({word!r})\n"
        f"sys.exit({code})\n"
    )
    worker.chmod(0o700)
    assert str(main.__globals__["WORKER"]) == "/usr/local/libexec/say-uncheese/card-worker"
    monkeypatch.setitem(main.__globals__, "WORKER", str(worker))
    assert main(ARGS) == code
    assert json.loads(record.read_text()) == [str(worker), "job-1", "foil-v1"]
    assert capsys.readouterr() == (word + "\n", "")


@pytest.mark.parametrize("recipe", TEMPLATES)
@pytest.mark.parametrize("job", ["0-a", "a" * 63])
def test_missing_worker(main, monkeypatch, tmp_path, capsys, job, recipe):
    monkeypatch.setitem(main.__globals__, "WORKER", str(tmp_path / "absent"))
    assert main(["--recipe", recipe, "--job", job]) != 0
    assert capsys.readouterr() == ("WORKER_MISSING\n", "")


def test_skill_explains_results():
    guide = (SKILL / "SKILL.md").read_text()
    assert "retried once" in guide
    for word in [*WORDS, "WORKER_MISSING", "WORKER_FAILED", "openshell-request-access", *TEMPLATES]:
        assert word in guide


@pytest.mark.parametrize("word", ["PICTURE_GONE", "CUT"])
def test_skill_ends_the_job_when_the_picture_is_taken_back(word):
    # A live helper read "rebuild once the plan has no picture", looked for a plan for three
    # minutes, and asked for the photo again (rehearsal, 2026-12-19). The host rebuilds.
    guide = (SKILL / "SKILL.md").read_text()
    (row,) = [line for line in guide.splitlines() if line.startswith(f"| {word} |")]
    assert "Final." in row and "Reply with this word" in row and "run nothing else" in row
    assert "Rebuild with" not in guide and "The host rebuilds the card" in guide


PART = '{"picture_bytes_received": 438025, "picture_bytes_declared": 996302}'


@pytest.mark.parametrize("received", [0, 438025, 996301])
def test_a_cut_job_stays_cut(main, monkeypatch, tmp_path, capsys, received):
    # A live helper ran the command again after CUT, read NO_ACCESS and went looking (2026-12-20).
    monkeypatch.setitem(main.__globals__, "STATE", str(tmp_path / "{}.json"))
    (tmp_path / "job-1.json").write_text(PART.replace("438025", str(received)))
    done = subprocess.CompletedProcess([], WORDS["NO_ACCESS"], "NO_ACCESS\n")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: done)
    assert main(ARGS) == WORDS["CUT"]
    assert capsys.readouterr() == ("CUT\n", "")


@pytest.mark.parametrize(
    "state",
    [
        None,
        "",
        "[]",
        "{}",
        "null",
        '{"picture_bytes_received": 5, "picture_bytes_declared": null}',
        '{"picture_bytes_received": "1", "picture_bytes_declared": "2"}',
        '{"picture_bytes_received": false, "picture_bytes_declared": true}',
        '{"picture_bytes_received": -1, "picture_bytes_declared": 2}',
        '{"picture_bytes_received": 996302, "picture_bytes_declared": 996302}',
    ],
)
def test_a_job_that_was_never_cut_can_ask_for_access(main, monkeypatch, tmp_path, capsys, state):
    monkeypatch.setitem(main.__globals__, "STATE", str(tmp_path / "{}.json"))
    if state is not None:
        (tmp_path / "job-1.json").write_text(state)
    (tmp_path / "job-2.json").write_text(PART)  # Another job's picture says nothing here.
    done = subprocess.CompletedProcess([], WORDS["NO_ACCESS"], "NO_ACCESS\n")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: done)
    assert main(ARGS) == WORDS["NO_ACCESS"]
    assert capsys.readouterr() == ("NO_ACCESS\n", "")


@pytest.mark.parametrize("word", [w for w in WORDS if w not in ("NO_ACCESS", "NO_PLAN")])
def test_only_a_lost_access_becomes_cut(main, monkeypatch, tmp_path, capsys, word):
    # A picture can also stop partway for another reason. The worker's own word stands.
    monkeypatch.setitem(main.__globals__, "STATE", str(tmp_path / "{}.json"))
    (tmp_path / "job-1.json").write_text(PART)
    done = subprocess.CompletedProcess([], WORDS[word], word + "\n")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: done)
    assert main(ARGS) == WORDS[word]
    assert capsys.readouterr() == (word + "\n", "")


@pytest.mark.parametrize("second", ["CARD_READY", "NO_PLAN", "NO_ACCESS", "INTAKE_FAILED"])
def test_retry_no_plan_once(main, monkeypatch, capsys, second):
    calls = []

    def run(argv, **options):
        calls.append((argv, options))
        word = ["NO_PLAN", second][len(calls) - 1]
        return subprocess.CompletedProcess(argv, WORDS[word], word + "\n")

    monkeypatch.setattr(subprocess, "run", run)
    assert main(ARGS) == WORDS[second]
    assert calls == [calls[0], calls[0]]
    assert capsys.readouterr() == (second + "\n", "")


@pytest.mark.parametrize(
    ("word", "code"),
    [(w, c) for w, c in WORDS.items() if w != "NO_PLAN"] + [("NO_PLAN", 1), ("NO_ACCESS", 5)],
)
def test_no_retry_for_other_results(main, monkeypatch, word, code):
    calls = []

    def run(argv, **options):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, code, word + "\n")

    monkeypatch.setattr(subprocess, "run", run)
    assert main(ARGS) == code
    assert len(calls) == 1


@pytest.mark.parametrize(
    "outcome",
    [
        PermissionError(),
        OSError(),
        subprocess.TimeoutExpired("worker", 120),
        subprocess.CompletedProcess([], 0, ""),
        subprocess.CompletedProcess([], 0, "  \n"),
        subprocess.CompletedProcess([], -9, "CARD_READY\n"),
    ],
    ids=["permission", "os-error", "timeout", "empty", "blank", "signal"],
)
def test_worker_failed(main, monkeypatch, capsys, outcome):
    def run(*args, **kwargs):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(subprocess, "run", run)
    assert main(ARGS) != 0
    assert capsys.readouterr() == ("WORKER_FAILED\n", "")


def test_worker_timeout(main, monkeypatch):
    def run(*args, **kwargs):
        assert kwargs.get("timeout") == 120
        return subprocess.CompletedProcess([], 0, "CARD_READY\n")

    monkeypatch.setattr(subprocess, "run", run)
    assert main(ARGS) == 0
