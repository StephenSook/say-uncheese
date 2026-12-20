"""OS04 harness logic that runs without a gateway: what makes an arm pass or fail."""

import json
from dataclasses import fields, replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from eval import run_cut_pair as cp
from services.picture.server import _Counts

REPO = Path(__file__).resolve().parents[2]
SIZE, BG = 120_000, 200_000
# A background download that ran from 1 s to 3 s on the sandbox clock, around a load at 2 s.
BG_OK = {"status": 200, "bytes": BG, "length": BG, "rc": 0, "error": None, "started": 1.0}
BG_OK |= {"ended": 3.0}


def row(**kw):
    base = {"requests": 1, "bytes_sent": 0, "completed": 0, "closed_client": 0,
            "closed_server": 0, "closed_ms": 0, "closed_first": "none"}  # fmt: skip
    return base | kw


def test_a_row_keeps_every_field_that_the_origin_counts():
    assert set(cp.ROW) == {field.name for field in fields(_Counts)}
    assert row() == cp.EMPTY | {"requests": 1}


def record(arm="push", **kw):
    r = cp.ArmRecord(
        arm=arm,
        job_id="os04-push-1-0",
        helper_id="helper-push-0",
        attempt="/tmp/a",
        sandbox="sb",
        pace={},
        picture_before=row(bytes_sent=20_000),
        picture_after=row(bytes_sent=40_000, closed_client=1, closed_first="client"),
        helper_bytes=32_768 if arm == "push" else SIZE,
        background_after=row(bytes_sent=BG, completed=1),
        background_fetch=BG_OK,
        pushed_version=7 if arm == "push" else None,
        loaded_hash="abc",
        nodename_before="n1",
        nodename_after="n1",
        sandbox_phase_after="Ready",
        card_reply="NO_ACCESS",
        cut={"status": "cut", "evidence": {"load": {"time_ms": 2_000}}},
        times={},
    )
    return replace(r, **kw)


def test_a_clean_push_arm_passes():
    assert cp.problems(record(), SIZE, BG) == []


def test_a_clean_withheld_arm_passes():
    r = record(
        "withhold",
        card_reply="CARD_READY",
        picture_after=row(bytes_sent=SIZE, completed=1),
        cut={"status": "not_cut", "evidence": {"reason": "no stale denial"}},
    )
    assert cp.problems(r, SIZE, BG) == []


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"helper_bytes": None}, "helper"),
        ({"helper_bytes": 0}, "helper"),
        ({"helper_bytes": True}, "helper"),
        ({"helper_bytes": SIZE}, "helper"),
        ({"nodename_after": "n2"}, "the sandbox changed"),
        ({"sandbox_phase_after": "Error"}, "not running"),
        ({"background_fetch": BG_OK | {"bytes": BG - 1}}, "did not finish in full"),
        ({"background_fetch": BG_OK | {"status": 403}}, "background download failed"),
        ({"background_fetch": BG_OK | {"bytes": BG - 1, "length": BG - 1}}, "in full"),
        ({"background_fetch": BG_OK | {"started": "1.0"}}, "not open across"),
        ({"background_fetch": BG_OK | {"ended": True}}, "not open across"),
        ({"background_fetch": BG_OK | {"rc": 1}}, "background download failed"),
        ({"background_fetch": BG_OK | {"error": "Boom: x"}}, "background download failed"),
        ({"background_fetch": BG_OK | {"length": None}}, "did not finish in full"),
        ({"background_fetch": {k: v for k, v in BG_OK.items() if k != "error"}}, "failed"),
        ({"background_after": row(bytes_sent=BG)}, "background origin did not count"),
        (
            {"background_before": row(bytes_sent=BG, completed=1)},
            "background origin did not count",
        ),  # fmt: skip
        ({"background_after": row(bytes_sent=BG, completed=1, closed_client=1)}, "closed early"),
        ({"background_fetch": BG_OK | {"ended": 1.5}}, "not open across"),
        ({"background_fetch": BG_OK | {"started": 2.5}}, "not open across"),
        ({"cut": {"status": "cut", "evidence": {}}}, "not open across"),
        ({"picture_before": row(requests=2, bytes_sent=20_000)}, "one open request"),
        ({"picture_before": row(bytes_sent=SIZE, completed=1)}, "one open request"),
        (
            {"picture_after": row(requests=2, bytes_sent=40_000, closed_client=2)},
            "new picture request",
        ),  # fmt: skip
        ({"cut": {"status": "not_cut", "evidence": {"reason": "x"}}}, "no cut: x"),
        ({"picture_after": row(bytes_sent=SIZE, closed_client=1)}, "whole picture"),
        ({"picture_after": row(bytes_sent=40_000)}, "still open"),
    ],
)
def test_each_push_arm_failure_is_named(change, problem):
    found = cp.problems(record(**change), SIZE, BG)
    assert any(problem in p for p in found), found


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"helper_bytes": None}, "helper"),
        ({"helper_bytes": SIZE - 1}, "helper"),
        ({"pushed_version": 3}, "pushed a policy"),
        ({"card_reply": "CUT"}, "card was not made"),
        ({"picture_after": row(bytes_sent=SIZE - 1, completed=1)}, "did not finish"),
        ({"picture_after": row(bytes_sent=SIZE, completed=1, closed_client=1)}, "closed the"),
        ({"picture_after": row(bytes_sent=SIZE, completed=1, closed_server=1)}, "closed the"),
        ({"picture_after": row(bytes_sent=SIZE, completed=2)}, "did not finish"),
        (
            {"picture_after": row(bytes_sent=40_000, closed_client=1, closed_first="client")},
            "did not finish",
        ),  # fmt: skip
        (
            {"picture_after": row(bytes_sent=SIZE, completed=1, closed_first="client")},
            "closed the withheld",
        ),  # fmt: skip
    ],
)
def test_each_withheld_arm_failure_is_named(change, problem):
    base = {"picture_after": row(bytes_sent=SIZE, completed=1), "card_reply": "CARD_READY"}
    found = cp.problems(record("withhold", **(base | change)), SIZE, BG)
    assert any(problem in p for p in found), found


def test_open_downloads_subtracts_every_end():
    assert cp.open_downloads(row(requests=3, completed=1, closed_client=1)) == 1
    assert cp.open_downloads(row(requests=2, closed_server=2)) == 0


H = "41b3ac09213d89f5beca33de697b07e3a875ff043ffa13b4a56786e0dbe9a2ba"


def load(ms, digest, message="Policy reloaded successfully", mirror=None):
    row = {"layer": cp.CONFIG, "event": "LOADED", "origin": "sandbox", "time_ms": ms}
    row["policy_hash"] = digest
    row["sandbox_message"] = message
    if mirror is not None:
        row["sandbox_time_ms"] = mirror
    return row


def test_loaded_hash_is_the_first_load_after_the_prior_with_the_pushed_prefix():
    records = [
        load(900, H, "Acknowledged initial policy revision as loaded"),
        load(1000, "9f5f" * 16),
        load(1200, H, mirror=1199),
        load(1300, H),
    ]
    assert cp._loaded_hash(records, 1000, H[:12]) == H
    assert cp._loaded_hash(records, 1300, H[:12]) is None
    assert cp._loaded_hash(records, 0, "deadbeef0000") is None
    assert cp._loaded_hash(records, 0, None) is None


def test_the_starting_load_with_the_same_hash_is_never_the_withdrawal():
    start = load(900, H, "Acknowledged initial policy revision as loaded")
    records = [start, load(1000, "aa" * 32)]
    assert cp._loaded_hash(records, 1000, H[:12]) is None


def test_parse_submitted_reads_one_version_and_prefix_from_either_stream():
    said = "\u2713 Policy version 3 submitted (hash: 41b3ac09213d)\n"
    assert cp.parse_submitted("", said) == (3, "41b3ac09213d")
    assert cp.parse_submitted(said, None) == (3, "41b3ac09213d")
    other = "\u2713 Policy version 4 submitted (hash: 0123456789ab)\n"
    assert cp.parse_submitted(said, other) is None
    assert cp.parse_submitted("", "Policy unchanged (version 2)") is None
    assert cp.submitted_hash({"submitted": [3, "41b3ac09213d"]}) == "41b3ac09213d"
    assert cp.submitted_hash({}) is None


def test_a_confirmation_for_another_version_is_not_our_push():
    said = "\u2713 Policy version 3 submitted (hash: 41b3ac09213d)\n"
    said += "\u2713 Policy version 4 loaded (active version: 4)\n"
    version, seen = cp.push_policy(_Gateway(_Out("", said)), "sb", Path("p.yaml"))
    assert version is None and seen["submitted"] == [3, "41b3ac09213d"]


def test_the_submitted_hash_is_parsed_before_the_saved_copy_is_cut_short():
    early = "\u2713 Policy version 3 submitted (hash: 41b3ac09213d)\n"
    late = "x" * 5000 + "\n\u2713 Policy version 3 loaded (active version: 3)\n"
    version, seen = cp.push_policy(_Gateway(_Out("", early + late)), "sb", Path("p.yaml"))
    assert version == 3 and seen["submitted"] == [3, "41b3ac09213d"]
    assert "submitted" not in seen["stderr"]


def test_a_pre_push_read_must_show_the_starting_load():
    helper = "helper-push-1"
    with pytest.raises(cp.CutError, match="starting policy load"):
        cp.prior_load([load(1000, H)], helper)


def test_pre_push_read_uses_the_open_job_before_the_final_record(tmp_path, monkeypatch):
    job = cp.CardJob("job-1", "helper", "agent:main:session", "picture", H, "globe-v1")
    attempt = tmp_path / "stamp-job-1"
    attempt.mkdir()
    gw = Mock()
    gw.logs.return_value = "log"
    gw.supervisor_ocsf_events.return_value = []
    initial = load(1000, H, cp.INITIAL) | {"source": "sandbox-logs.txt"}
    monkeypatch.setattr(cp, "collect", lambda *_: [initial])
    assert cp.read_prior_load(Mock(evidence_root=tmp_path), gw, "sb", job, job.helper_id) == 1000
    snap = json.loads((attempt / "pre-push/job.json").read_text())
    assert snap["job_id"] == job.job_id and snap["picture_path"] == job.picture_path
    assert not (attempt / "job.json").exists()


def test_eval_policy_adds_only_the_control_rule(tmp_path):
    base = REPO / "policy" / "helper.base.yaml"
    out = cp.eval_policy(base, "Backgrounds.34-139-149-224.sslip.io", tmp_path / "p.yaml")
    text = out.read_text()
    assert text.startswith(base.read_text().rstrip("\n"))
    assert "host: backgrounds.34-139-149-224.sslip.io" in text
    assert text.count("binaries:") == 2 and "/usr/bin/python3.12" in text
    assert "pictures." not in text  # no picture grant in either arm's starting policy


@pytest.mark.parametrize("host", ["", "a b", "x;y", "h/p"])
def test_eval_policy_refuses_odd_hosts(tmp_path, host):
    with pytest.raises(cp.CutError):
        cp.eval_policy(REPO / "policy" / "helper.base.yaml", host, tmp_path / "p.yaml")


class _Out:
    def __init__(self, stdout, stderr="", returncode=0):
        self.stdout, self.stderr, self.returncode = stdout, stderr, returncode


class _Gateway:
    def __init__(self, out):
        self.out, self.calls = out, []

    def run(self, *args, timeout, check=True):
        self.calls.append(args)
        return self.out


def test_failed_push_keeps_output_without_confirming(monkeypatch):
    from services.broker.gateway import Gateway

    out = _Out("Policy version 3 loaded (active version: 3)\n", "failed", 1)
    monkeypatch.setattr("services.broker.gateway.subprocess.run", Mock(return_value=out))
    gateway = Mock(cli="openshell")
    gateway.run = Gateway.run.__get__(gateway)
    version, seen = cp.push_policy(gateway, "sb", Path("p.yaml"))
    assert version is None
    assert seen == dict(returncode=1, stdout=out.stdout, stderr=out.stderr, submitted=None)


def test_push_policy_returns_the_loaded_version_and_keeps_the_output():
    said = "Policy version 3 submitted\n\u2713 Policy version 3 loaded (active version: 3)\n"
    gw = _Gateway(_Out(said))
    version, seen = cp.push_policy(gw, "sb", Path("p.yaml"))
    assert version == 3
    assert "loaded" in seen["stdout"] and seen["returncode"] == 0
    assert gw.calls == [("policy", "set", "sb", "--policy", "p.yaml", "--yes", "--wait")]


@pytest.mark.parametrize(
    "stdout",
    [
        "! Policy version 3 was superseded (active version: 4)\n",
        "Policy version 3 failed to load: bad rule\n",
        "Policy unchanged (version 2)\n",
        "note: Policy version 3 loaded (active version: 3) is what we want\n",
        "",
    ],
)
def test_push_policy_without_a_whole_loaded_line_is_unconfirmed(stdout):
    version, seen = cp.push_policy(_Gateway(_Out(stdout)), "sb", Path("p.yaml"))
    assert version is None and seen["stdout"] == stdout


def test_push_policy_reads_the_confirmation_from_stderr():
    # What OpenShell 0.1.12 printed in the OS04 live run on 2026-12-18.
    said = "\u2713 Policy version 3 submitted (hash: 41b3ac09213d)\n"
    said += "\u2713 Policy version 3 loaded (active version: 3)\n"
    version, seen = cp.push_policy(_Gateway(_Out("", said)), "sb", Path("p.yaml"))
    assert version == 3 and seen["stderr"] == said


def test_an_unconfirmed_push_is_a_problem_that_quotes_openshell():
    said = "! Policy version 3 was superseded (active version: 4)"
    r = record(pushed_version=None, push_output={"stdout": said + "\n"})
    found = cp.problems(r, SIZE, BG)
    assert any("did not confirm the push" in p and "superseded" in p for p in found)


def test_sanitized_removes_ids_and_local_paths(tmp_path):
    secret = "A" * 32
    text = f'{{"path": "/p/{secret}", "attempt": "{tmp_path.resolve()}/evidence/x"}}'
    out = cp.sanitized(text, {secret: "<picture>"}, tmp_path)
    assert secret not in out and str(tmp_path.resolve()) not in out
    assert '"/p/<picture>"' in out and '"evidence/x"' in out


def test_sanitized_refuses_a_short_secret(tmp_path):
    with pytest.raises(cp.CutError, match="short secret"):
        cp.sanitized("abc", {"abc": "<x>"}, tmp_path)


def test_another_helpers_starting_load_does_not_count(tmp_path):
    other = load(900, H, "Acknowledged initial policy revision as loaded") | {"helper_id": "h2"}
    with pytest.raises(cp.CutError, match="starting policy load"):
        cp.prior_load([other, load(1000, H)], "h1")


def test_sanitized_json_scrubs_values_before_encoding(tmp_path):
    root = tmp_path / "caf\u00e9"
    root.mkdir()
    secret = "B" * 32
    obj = {"attempt": f"{root.resolve()}/evidence/x", f"/p/{secret}": [secret]}
    out = cp.sanitized_json(obj, {secret: "<picture>"}, root)
    assert secret not in out and "caf" not in out
    assert '"evidence/x"' in out and "<picture>" in out


class _Admin:
    def __init__(self, report):
        self.report = report

    def counters(self, _asset_id):
        return self.report


def _asset(report):
    return cp.Asset("h", "A" * 32, "0", SIZE, _Admin(report), "/p/")


def test_open_waits_quietly_before_the_first_request():
    assert cp._open(_asset({"helpers": {}}), "h1", 1) is None


def test_a_missing_row_after_the_arm_is_an_error():
    with pytest.raises(cp.CutError, match="no counters for h1"):
        cp._row({"helpers": {}}, "h1")
