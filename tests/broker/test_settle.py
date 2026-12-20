"""LP14b: a helper stays quarantined until no write is in flight, no draft is pending and
two readbacks agree. A late grant is found and removed by another push."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from threading import Event

import pytest

from services.broker import settle as st

RULES = [dict(host="pictures.example.test", port=443, method="GET", path="/p/drawing-1")]


def span(rid: str) -> str:
    # The request span the gateway prints before each line (the format of gateway.log).
    return (
        f'2026-12-18T16:33:05.980756Z  INFO request{{method=POST path="/openshell.v1.OpenShell/'
        f'UpdateConfig" request_id="{rid}" otel.name=openshell.v1.OpenShell/UpdateConfig}}: '
    )


def evaluated(rid: str, did: str) -> str:
    return span(rid) + (
        "openshell_gateway_interceptors::runtime: gateway interceptor evaluated "
        'interceptor=withdrawal-guard binding_id=validate-UpdateConfig phase="validate" '
        'service=openshell.v1.OpenShell method=UpdateConfig decision="allow" patch_count=0 '
        f'log_annotations={{"decision_id": "{did}", "decision": "allow"}}'
    )


def answered(rid: str) -> str:
    return span(rid) + "openshell_server::multiplex: response status=200 latency_ms=2"


def decision(did: str, rev: int, decision="allow", method="UpdateConfig", phase="validate"):
    return json.dumps(
        {"decision_id": did, "method": method, "phase": phase, "decision": decision,
         "ledger_revision": rev}
    )  # fmt: skip


def logs(tmp_path, rows, lines):
    d, g = tmp_path / "decisions.jsonl", tmp_path / "gateway.log"
    d.write_text("".join(r + "\n" for r in rows))
    g.write_text("".join(x + "\n" for x in lines))
    return d, g


def test_an_answered_write_is_not_in_flight(tmp_path):
    d, g = logs(tmp_path, [decision("a1", 1)], [evaluated("r1", "a1"), answered("r1")])
    assert st.writes_in_flight(d, g) == []


def test_an_allowed_write_with_no_answer_is_in_flight(tmp_path):
    d, g = logs(tmp_path, [decision("a1", 1)], [evaluated("r1", "a1")])
    assert st.writes_in_flight(d, g) == ["a1"]


def test_a_decision_the_gateway_has_not_logged_is_in_flight(tmp_path):
    d, g = logs(tmp_path, [decision("a1", 1)], [])
    assert st.writes_in_flight(d, g) == ["a1"]


def test_another_requests_answer_does_not_count(tmp_path):
    d, g = logs(tmp_path, [decision("a1", 1)], [evaluated("r1", "a1"), answered("r2")])
    assert st.writes_in_flight(d, g) == ["a1"]


@pytest.mark.parametrize(
    "row",
    [
        decision("a1", 1, decision="deny"),
        decision("a1", 1, decision="observe", phase="post_commit"),
    ],
)
def test_only_allowed_validations_count(tmp_path, row):
    d, g = logs(tmp_path, [row], [])
    assert st.writes_in_flight(d, g) == []


def test_an_unreadable_decision_row_counts_as_in_flight(tmp_path):
    d, g = logs(tmp_path, ["{torn"], [])
    assert st.writes_in_flight(d, g) == ["(unreadable decision row)"]


def test_a_missing_gateway_log_leaves_every_allowed_write_in_flight(tmp_path):
    d, _ = logs(tmp_path, [decision("a1", 1)], [])
    assert st.writes_in_flight(d, tmp_path / "absent.log") == ["a1"]


# --- the quarantine loop -----------------------------------------------------------


@dataclass
class Got:
    version: int
    policy: object
    problem: str | None = None


class Gateway:
    """Scripted readbacks: each effective() returns the next state; push resets to clean."""

    def __init__(self, states, after_push=None):
        self.states = list(states)
        self.after_push = after_push or [Got(99, "clean")]
        self.pushes = 0
        self.drafts = []
        self.rejected = []

    def effective(self, sandbox, timeout=None):
        return self.states.pop(0) if len(self.states) > 1 else self.states[0]

    def push(self, sandbox, path, timeout=None):
        self.pushes += 1
        self.states = list(self.after_push)
        return self.states[0].version

    def pending(self, sandbox, timeout=None):
        return list(self.drafts)

    def reject(self, sandbox, chunk_id, reason, timeout=None):
        self.rejected.append((chunk_id, reason))
        self.drafts.remove(chunk_id)


def grants(policy, rules):
    return ["picture"] if policy == "grant" else []


def make(gw, in_flight=lambda timeout: [], deadline=30.0, max_pushes=3):
    now = [0.0]
    events = []

    def sleep(seconds):
        now[0] += seconds

    settle = st.Settle(
        policies=gw, drafts=gw, in_flight=in_flight, grants=grants,
        interval=2.0, deadline=deadline, max_pushes=max_pushes,
        sleep=sleep, clock=lambda: now[0],
    )  # fmt: skip

    def record(name, **fields):
        events.append((name, fields))

    return settle, events, now


def run(settle, events):
    return settle.settle("sb-0", Path("p.yaml"), RULES, lambda n, **f: events.append((n, f)))


def names(events):
    return [n for n, _ in events]


def test_two_agreeing_clean_readbacks_settle(tmp_path):
    gw = Gateway([Got(5, "clean")])
    settle, events, now = make(gw)
    assert run(settle, events) == st.SETTLED
    assert names(events) == ["quarantine.settled"]
    assert events[-1][1] == {"version": 5, "repushes": 0}
    assert now[0] == 2.0  # one interval between the two readbacks


def test_readbacks_that_disagree_keep_waiting(tmp_path):
    gw = Gateway([Got(5, "clean"), Got(6, "clean"), Got(6, "clean")])
    settle, events, now = make(gw)
    assert run(settle, events) == st.SETTLED
    assert events[-1][1]["version"] == 6 and now[0] == 4.0


def test_pending_drafts_are_rejected_before_settling(tmp_path):
    gw = Gateway([Got(5, "clean")])
    gw.drafts = ["c1", "c2"]
    settle, events, _ = make(gw)
    assert run(settle, events) == st.SETTLED
    assert gw.rejected == [("c1", st.REJECT_REASON), ("c2", st.REJECT_REASON)]
    assert names(events)[:2] == ["quarantine.draft_rejected", "quarantine.draft_rejected"]


def test_a_late_grant_is_found_and_removed_by_another_push(tmp_path):
    gw = Gateway([Got(7, "grant")], after_push=[Got(8, "clean")])
    settle, events, _ = make(gw)
    assert run(settle, events) == st.SETTLED
    assert names(events) == [
        "quarantine.late_grant_found",
        "quarantine.repushed",
        "quarantine.settled",
    ]
    assert gw.pushes == 1 and events[-1][1] == {"version": 8, "repushes": 1}


def test_a_grant_that_keeps_coming_back_never_settles(tmp_path):
    gw = Gateway([Got(7, "grant")], after_push=[Got(8, "grant")])
    settle, events, _ = make(gw, max_pushes=2)
    assert run(settle, events) == st.NOT_SETTLED
    assert gw.pushes == 2
    assert events[-1] == ("quarantine.could_not_settle", {"reason": "the grant keeps coming back"})


def test_a_write_in_flight_holds_the_quarantine_until_it_answers(tmp_path):
    busy = [["a1"], ["a1"], [], [], []]
    gw = Gateway([Got(5, "clean")])
    settle, events, _ = make(gw, in_flight=lambda timeout: busy.pop(0) if busy else [])
    assert run(settle, events) == st.SETTLED
    assert names(events).count("quarantine.write_in_flight") == 2


def test_a_write_that_never_answers_ends_in_could_not_settle(tmp_path):
    gw = Gateway([Got(5, "clean")])
    settle, events, _ = make(gw, in_flight=lambda timeout: ["a1"], deadline=10.0)
    assert run(settle, events) == st.NOT_SETTLED
    assert events[-1] == ("quarantine.could_not_settle", {"reason": "out of time"})


def test_a_draft_that_arrives_between_readbacks_is_rejected_first(tmp_path):
    gw = Gateway([Got(5, "clean")])
    settle, events, _ = make(gw)
    real = gw.effective
    arrived = []

    def effective(sandbox, timeout=None):
        if not arrived:
            arrived.append(1)
            gw.drafts.append("late")
        return real(sandbox)

    gw.effective = effective
    assert run(settle, events) == st.SETTLED
    assert gw.rejected == [("late", st.REJECT_REASON)]


def test_an_unusable_readback_is_not_agreement(tmp_path):
    gw = Gateway([Got(5, "clean", "configuration not admitted"), Got(5, "clean"), Got(5, "clean")])
    settle, events, _ = make(gw)
    assert run(settle, events) == st.SETTLED
    assert names(events)[0] == "quarantine.readback_unusable"


def test_a_readback_older_than_the_push_is_not_agreement():
    gw = Gateway([Got(7, "grant")], after_push=[Got(6, "clean"), Got(8, "clean"), Got(8, "clean")])
    gw.push = lambda sandbox, path, timeout=None: (
        setattr(gw, "states", [Got(6, "clean"), Got(8, "clean"), Got(8, "clean")]) or 8
    )
    settle, events, _ = make(gw)
    assert run(settle, events) == st.SETTLED
    unusable = [f for n, f in events if n == "quarantine.readback_unusable"]
    assert unusable == [{"reason": "older than the newest version seen"}]
    assert events[-1][1]["version"] == 8


def test_a_readback_never_goes_back_below_an_earlier_clean_one():
    gw = Gateway([Got(5, "clean"), Got(4, "clean"), Got(5, "clean"), Got(5, "clean")])
    settle, events, _ = make(gw)
    assert run(settle, events) == st.SETTLED
    assert (
        "quarantine.readback_unusable",
        {"reason": "older than the newest version seen"},
    ) in events


def test_an_unreadable_decision_log_holds_the_helper_until_the_deadline():
    def broken(timeout):
        raise FileNotFoundError("decisions.jsonl")

    gw = Gateway([Got(5, "clean")])
    settle, events, _ = make(gw, in_flight=broken, deadline=6.0)
    assert run(settle, events) == st.NOT_SETTLED
    assert ("quarantine.readback_unusable", {"reason": "FileNotFoundError"}) in events
    assert "quarantine.settled" not in names(events)


def test_a_gateway_error_on_drafts_is_not_read_as_no_drafts():
    import grpc

    class Down(grpc.RpcError):
        pass

    gw = Gateway([Got(5, "clean")])

    def pending(sandbox, timeout=None):
        raise Down()

    gw.pending = pending
    settle, events, _ = make(gw, deadline=6.0)
    assert run(settle, events) == st.NOT_SETTLED
    assert ("quarantine.readback_unusable", {"reason": "Down"}) in events


def test_the_production_quarantine_reads_both_logs(tmp_path):
    d, g = logs(tmp_path, [decision("a1", 1)], [evaluated("r1", "a1")])

    class Harness:
        decisions_since = (d, 0)

    q = st.for_gateway(Harness(), Gateway([Got(5, "clean")]), grants, g)
    assert q.in_flight(10) == ["a1"]
    g.write_text(g.read_text() + answered("r1") + "\n")
    assert q.in_flight(10) == []
    assert isinstance(q.drafts, st.GatewayDrafts)


def test_a_write_seen_only_at_the_final_check_delays_settling():
    calls = iter([[], [], ["late"]])
    gw = Gateway([Got(5, "clean")])
    settle, events, now = make(gw, in_flight=lambda timeout: next(calls, []))
    assert run(settle, events) == st.SETTLED
    assert now[0] == 4.0  # the clean pair at 2 s did not settle; the next one did


def test_a_final_check_that_cannot_read_does_not_settle():
    calls = iter([[], [], OSError("decisions.jsonl")])

    def in_flight(timeout):
        got = next(calls, [])
        if isinstance(got, Exception):
            raise got
        return got

    gw = Gateway([Got(5, "clean")])
    settle, events, now = make(gw, in_flight=in_flight)
    assert run(settle, events) == st.SETTLED
    assert ("quarantine.readback_unusable", {"reason": "OSError"}) in events
    assert now[0] == 4.0


def test_a_decision_with_no_revision_counts_as_in_flight(tmp_path):
    row = json.dumps({"decision_id": "a1", "method": "UpdateConfig", "decision": "allow"})
    d, g = logs(tmp_path, [row], [])
    assert st.writes_in_flight(d, g) == ["a1"]


@pytest.mark.parametrize(
    "method", ["ApproveDraftChunk", "UndoDraftChunk", "UpdateSandbox", "CreateSandbox"]
)
def test_every_guarded_write_counts_not_only_update_config(tmp_path, method):
    d, g = logs(tmp_path, [decision("a1", 1, method=method)], [])
    assert st.writes_in_flight(d, g) == ["a1"]


def test_a_response_before_the_evaluation_does_not_count(tmp_path):
    d, g = logs(tmp_path, [decision("a1", 1)], [answered("r1"), evaluated("r1", "a1")])
    assert st.writes_in_flight(d, g) == ["a1"]


def test_a_response_on_another_path_does_not_count(tmp_path):
    other = answered("r1").replace("/UpdateConfig", "/GetSandboxConfig")
    d, g = logs(tmp_path, [decision("a1", 1)], [evaluated("r1", "a1"), other])
    assert st.writes_in_flight(d, g) == ["a1"]


def test_a_request_id_seen_twice_stays_in_flight(tmp_path):
    rows = [decision("a1", 1), decision("a2", 1)]
    lines = [evaluated("r1", "a1"), evaluated("r1", "a2"), answered("r1")]
    d, g = logs(tmp_path, rows, lines)
    assert st.writes_in_flight(d, g) == ["a1", "a2"]


def test_two_responses_for_one_request_stay_in_flight(tmp_path):
    lines = [evaluated("r1", "a1"), answered("r1"), answered("r1")]
    d, g = logs(tmp_path, [decision("a1", 1)], lines)
    assert st.writes_in_flight(d, g) == ["a1"]


def test_the_evaluation_line_names_any_guarded_method(tmp_path):
    line = evaluated("r1", "a1").replace("validate-UpdateConfig", "validate-ApproveDraftChunk")
    line = line.replace("/UpdateConfig", "/ApproveDraftChunk")
    reply = answered("r1").replace("/UpdateConfig", "/ApproveDraftChunk")
    d, g = logs(tmp_path, [decision("a1", 1, method="ApproveDraftChunk")], [line, reply])
    assert st.writes_in_flight(d, g) == []


@pytest.mark.parametrize(
    "setup, reason",
    [
        (lambda gw: gw.drafts.append("c1"), "a draft is pending"),
        (lambda gw: setattr(gw, "states", [Got(5, "grant")]), "the grant came back"),
        (lambda gw: setattr(gw, "states", [Got(5, "clean", "no policy")]), "no policy"),
    ],
)
def test_the_final_check_names_what_is_not_settled(setup, reason):
    gw = Gateway([Got(5, "clean")])
    setup(gw)
    settle, _, _ = make(gw)
    assert settle.final_check("sb-0", RULES) == reason


def test_the_final_check_sees_a_write_in_flight_and_a_read_error():
    gw = Gateway([Got(5, "clean")])
    settle, _, _ = make(gw, in_flight=lambda timeout: ["a1"])
    assert settle.final_check("sb-0", RULES) == "a write is in flight"

    def broken(timeout):
        raise OSError("gone")

    settle, _, _ = make(gw, in_flight=broken)
    assert settle.final_check("sb-0", RULES) == "OSError"
    settle, _, _ = make(Gateway([Got(5, "clean")]))
    assert settle.final_check("sb-0", RULES) is None


def test_a_decision_at_a_newer_revision_counts(tmp_path):
    d, g = logs(tmp_path, [decision("a1", 3)], [])
    assert st.writes_in_flight(d, g) == ["a1"]


def test_the_floor_keeps_a_readback_older_than_the_verified_version_out():
    gw = Gateway([Got(1, "clean")])
    settle, events, _ = make(gw, deadline=6.0)
    got = settle.settle(
        "sb-0", Path("p.yaml"), RULES, lambda n, **f: events.append((n, f)), floor=2
    )
    assert got == st.NOT_SETTLED
    assert (
        "quarantine.readback_unusable",
        {"reason": "older than the newest version seen"},
    ) in events


def test_the_final_check_refuses_a_version_below_its_floor():
    settle, _, _ = make(Gateway([Got(4, "clean")]))
    assert settle.final_check("sb-0", RULES, floor=5) == "older than the newest version seen"
    assert settle.final_check("sb-0", RULES, floor=4) is None


def test_a_slow_readback_cannot_settle_past_the_deadline():
    gw = Gateway([Got(5, "clean")])
    # The second readback starts at 7 s, before the 8 s deadline, and ends at 12 s.
    settle, events, now = make(gw, deadline=8.0)
    real = gw.effective

    def slow(sandbox, timeout=None):
        now[0] += 5.0
        return real(sandbox)

    gw.effective = slow
    assert run(settle, events) == st.NOT_SETTLED
    assert "quarantine.settled" not in names(events)


def test_sleeps_never_run_past_the_deadline():
    gw = Gateway([Got(5, "clean")])
    slept = []
    now = [0.0]

    def sleep(seconds):
        slept.append(seconds)
        now[0] += seconds

    settle = st.Settle(
        policies=gw, drafts=gw, in_flight=lambda timeout: ["a1"], grants=grants,
        interval=2.0, deadline=3.0, sleep=sleep, clock=lambda: now[0],
    )  # fmt: skip
    assert settle.settle("sb-0", Path("p.yaml"), RULES, lambda n, **f: None) == st.NOT_SETTLED
    assert slept == [2.0, 1.0]


def test_a_failed_push_holds_the_helper_and_names_why():
    import subprocess

    gw = Gateway([Got(7, "grant")])

    def push(sandbox, path, timeout=None):
        raise subprocess.CalledProcessError(1, ["openshell", "policy", "set"])

    gw.push = push
    settle, events, _ = make(gw)
    assert run(settle, events) == st.NOT_SETTLED
    name, fields = events[-1]
    assert name == "quarantine.could_not_settle"
    assert fields["reason"].startswith("push failed: CalledProcessError(")


def test_a_failed_grant_check_holds_the_helper():
    def broken(policy, rules):
        raise KeyError("endpoints")

    gw = Gateway([Got(5, "clean")])
    settle, events, _ = make(gw)
    settle.grants = broken
    assert run(settle, events) == st.NOT_SETTLED
    assert events[-1] == (
        "quarantine.could_not_settle",
        {"reason": "grant check failed: KeyError('endpoints')"},
    )
    assert settle.final_check("sb-0", RULES) == "grant check failed: KeyError('endpoints')"


def test_a_stale_readback_that_grants_does_not_use_up_a_push():
    gw = Gateway([Got(1, "grant"), Got(5, "clean"), Got(5, "clean")])
    settle, events, _ = make(gw)
    got = settle.settle(
        "sb-0", Path("p.yaml"), RULES, lambda n, **f: events.append((n, f)), floor=2
    )
    assert got == st.SETTLED and gw.pushes == 0
    assert "quarantine.late_grant_found" not in names(events)


def started(when):
    return f"{when}  INFO openshell_server::cli: Starting OpenShell server bind=127.0.0.1:17691"


def timed(did, rev, when):
    row = json.loads(decision(did, rev))
    row["time"] = when
    return json.dumps(row)


@pytest.mark.parametrize(
    "stamp",
    [
        "2026-12-18T16:29:49+00:00",
        "2026-12-18T16:29:50+00:00",
        "2026-12-18T16:30:00+00:60",
        "invalid",
    ],
)
def test_startup_time_cannot_retire_an_unanswered_write(tmp_path, stamp):
    d, g = logs(tmp_path, [timed("ab", 1, stamp)], [started("2026-12-18T16:30:00.000000Z")])
    assert st.writes_in_flight(d, g) == ["ab"]


def test_a_log_with_no_startup_line_skips_nothing(tmp_path):
    rotated = answered("r9")  # stamped, but not the gateway's startup line
    d, g = logs(tmp_path, [timed("old", 1, "2026-12-18T16:00:00+00:00")], [rotated])
    assert st.writes_in_flight(d, g) == ["old"]


def test_multiple_startup_lines_retire_nothing(tmp_path):
    rows = [timed("between", 1, "2026-12-18T16:20:00+00:00")]
    lines = [started("2026-12-18T16:10:00.000000Z"), started("2026-12-18T16:30:00.000000Z")]
    d, g = logs(tmp_path, rows, lines)
    assert st.writes_in_flight(d, g) == ["between"]


def test_an_empty_gateway_log_keeps_every_decision(tmp_path):
    d, g = logs(tmp_path, [timed("old", 1, "2026-12-18T16:00:00+00:00")], [])
    assert st.writes_in_flight(d, g) == ["old"]


def test_a_decision_time_without_a_zone_still_counts(tmp_path):
    d, g = logs(
        tmp_path,
        [timed("naive", 1, "2026-12-18T16:00:00")],
        [started("2026-12-18T16:30:00.000000Z")],
    )
    assert st.writes_in_flight(d, g) == ["naive"]


def test_epoch_offset_is_in_bytes_and_truncation_holds_deletion(tmp_path):
    d, g = logs(tmp_path, ['{"old":"é"}'], [])
    offset = d.stat().st_size
    with d.open("a") as out:
        out.write(decision("ab", 4) + "\n")
    assert st.writes_in_flight(d, g, offset) == ["ab"]
    d.write_bytes(b"")
    assert st.writes_in_flight(d, g, offset) == ["(decisions file shorter than its epoch)"]


def test_unguarded_gateway_has_no_epoch(tmp_path):
    from services.broker.gateway import Gateway as Harness

    with pytest.raises(ValueError, match="guarded"):
        st.for_gateway(Harness(), Gateway([]), grants, tmp_path / "gateway.log")


def test_no_repush_after_a_read_consumes_the_deadline():
    gw = Gateway([Got(7, "grant")])
    settle, events, now = make(gw, deadline=3)

    def slow(sandbox, timeout=None):
        now[0] += 4
        return Got(7, "grant")

    gw.effective = slow
    assert run(settle, events) == st.NOT_SETTLED
    assert gw.pushes == 0
    assert events[-1][1] == {"reason": "out of time"}


@pytest.mark.parametrize("hook", ["blocks", "raises", "overruns"])
def test_collecting_proof_never_stops_the_second_push(hook):
    gw = Gateway([Got(7, "grant")])
    settle, events, now = make(gw, deadline=3)
    seen, release = [], Event()

    def snapshot(sandbox, late):
        seen.append((sandbox, gw.pushes, late))
        if hook == "blocks":
            release.wait(30)
        if hook == "raises":
            raise RuntimeError
        now[0] += 3 if hook == "overruns" else 0

    settle.before_repush = snapshot
    settle.proof_wait = 0.05
    try:
        outcome = run(settle, events)
    finally:
        release.set()
    assert outcome == (st.NOT_SETTLED if hook == "overruns" else st.SETTLED)
    ((sandbox, pushes, late),) = seen
    assert (sandbox, pushes) == ("sb-0", 0) and gw.pushes == 1
    # Proof that arrives after the push started must be thrown away.
    assert late.is_set()


def test_no_second_reject_past_deadline():
    gw = Gateway([Got(5, "clean")])
    gw.drafts = ["a", "b"]
    settle, events, now = make(gw, deadline=3)
    reject = gw.reject

    def slow(sandbox, chunk_id, reason, timeout=None):
        reject(sandbox, chunk_id, reason)
        now[0] += 3

    gw.reject = slow
    assert run(settle, events) == st.NOT_SETTLED
    assert gw.drafts == ["b"]


@pytest.mark.parametrize("deadline, expected", [(9, 7), (180, 120)])
def test_repush_timeout_uses_remaining_budget(deadline, expected):
    gw = Gateway([Got(7, "grant")])
    settle, events, now = make(gw, deadline=deadline)
    seen = []
    push = gw.push

    def delayed(sandbox, timeout=None):
        now[0] += 2
        return gw.states[0]

    def timed_push(sandbox, path, timeout=None):
        seen.append(timeout)
        return push(sandbox, path)

    gw.effective, gw.push = delayed, timed_push
    assert run(settle, events) == st.SETTLED
    assert seen == [expected]


def test_gateway_log_window_cannot_answer_a_missing_evaluation(tmp_path, monkeypatch):
    rows = [decision("ab", 2), decision("cd", 3)]
    tail = [answered("r1"), evaluated("r2", "cd"), answered("r2")]
    d, g = logs(tmp_path, rows, [evaluated("r1", "ab"), "padding", *tail])
    limit = len(("\n".join(tail) + "\n").encode()) + 3
    monkeypatch.setattr(st, "LOG_LIMIT", limit, raising=False)
    assert st.writes_in_flight(d, g) == ["ab"]


def test_log_read_respects_timeout(tmp_path):
    d, g = logs(tmp_path, [decision("ab", 2)], [])
    with pytest.raises(TimeoutError):
        st.writes_in_flight(d, g, timeout=0)
