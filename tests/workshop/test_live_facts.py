"""Replay the recorded policy load, transfer and gateway refusal on fresh reads."""

import json
from pathlib import Path
from subprocess import CompletedProcess
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock

import grpc
import pytest

from services.broker.takeback import GatewayPolicies, HelperBinding
from tests.evidence.test_facts import (
    ALLOW,
    BOX,
    DECISION,
    DENY,
    DONE,
    FIXTURES,
    HASH,
    HELPER,
    HOST,
    JOB,
    LOAD,
    LOAD_MS,
    OPEN,
    OTHER_LOAD,
    REQUEST,
    SHORT,
    SIZE,
    STALE,
    at,
    record,
)

SUBMIT = f"\u2713 Policy version 3 submitted (hash: {HASH[:12]})\n"
LOADED = "\u2713 Policy version 3 loaded (active version: 3)\n"
HELP = HelperBinding(HELPER, BOX, Path("base.yaml"))
INITIAL = at(LOAD, LOAD_MS - 100).replace(
    "Policy reloaded successfully", "Acknowledged initial policy revision"
)

RUN = "a" * 32


def report(helpers, run=RUN, at_takeback=None, **fields):
    """The origin's counts now and at the take-back, which are the same unless given."""
    counts = {"helpers": helpers, "folded_ids": 0} | fields
    return {"run": run, "at_takeback": at_takeback or counts} | counts


def test_push_keeps_only_the_latest_matching_submission():
    gateway = MagicMock()
    policies = GatewayPolicies(gateway)
    for text in (
        SUBMIT,
        "",
        SUBMIT.replace("version 3", "version 2"),
        "error: " + SUBMIT,
        SUBMIT + SUBMIT.replace(HASH[:12], "a" * 12),
    ):
        gateway.run.return_value = CompletedProcess([], 0, "", text + LOADED)
        assert policies.push(BOX, HELP.replacement_policy) == 3
        assert policies.submitted.get(BOX) == ((3, HASH[:12]) if text == SUBMIT else None)


@pytest.fixture
def live(tmp_path, monkeypatch):
    from services.workshop import live_facts as module

    attempt = tmp_path / "attempt"
    attempt.mkdir()
    (attempt / "job.json").write_bytes((FIXTURES / "job.json").read_bytes())
    (attempt / "summary.json").write_text(
        json.dumps(dict(job_id=JOB["job_id"], sandbox=BOX, ledger_version=1, errors=[]))
    )
    (attempt / "log-settle.json").write_text(json.dumps({"allow_lines": 1}))
    gateway = MagicMock(state=tmp_path)
    decisions = tmp_path / "decisions.jsonl"
    decisions.touch()
    gateway.decisions_since = (decisions, 0)
    gateway.supervisor_ocsf_events.side_effect = lambda box: [record(x) for x in case.logs]
    case = SimpleNamespace(
        logs=[INITIAL],
        row=DONE.copy(),
        states={1: "rebuilt"},
        decision=DECISION | {"matched_rule_id": "p-2"},
        gateway=gateway,
    )

    def run(*args, **kwargs):
        if args[0] == "logs":
            return CompletedProcess(args, 0, "\n".join(case.logs), "")
        return CompletedProcess(args, 0, "", SUBMIT + LOADED)

    gateway.run.side_effect = run
    gateway.exec.return_value = CompletedProcess([], 1, "NO_ACCESS", "")
    admin = MagicMock()
    admin.counters.side_effect = lambda asset: report({HELPER: case.row})
    case.admin = admin
    policies = GatewayPolicies(gateway)
    case.policies = policies
    case.facts = module.LiveFacts(
        policies,
        admin,
        JOB["asset_id"],
        HOST,
        SIZE,
        {HELPER: attempt},
        lambda helper: case.states,
        revision=lambda: 2,
        withdrawal_revision=lambda: 2,
        origin_runs={JOB["asset_id"]: RUN},
        settle_seconds=0,
        # Missing records here fail at once; the bounded wait has its own tests.
        turn_wait_seconds=0,
    )

    def update(request, timeout):
        assert request.sandbox == BOX and timeout > 0
        rule = request.merge_operations[0].add_rule.rule
        assert rule.endpoints[0].rules[0].allow.path == JOB["picture_path"]
        with decisions.open("a") as stream:
            print(json.dumps(case.decision), file=stream)
        if case.decision["decision"] == "deny":
            error = grpc.RpcError()
            error.code = lambda: grpc.StatusCode.PERMISSION_DENIED
            raise error

    monkeypatch.setattr(
        module.rpc, "OpenShellStub", lambda channel: SimpleNamespace(UpdateConfig=update)
    )
    case.request = tmp_path / "gateway-ocsf.jsonl"
    case.request.write_text(json.dumps(REQUEST))
    case.log = tmp_path / "gateway.log"
    case.log.write_text((FIXTURES / "gateway/gateway.log.txt").read_text())
    return case


def push(case):
    case.facts.before_push(HELP)
    case.policies.push(BOX, HELP.replacement_policy)
    case.logs.append(LOAD)


def test_cut_uses_the_snapshot_even_if_the_origin_mutates_its_row(live):
    live.row.update(OPEN)
    push(live)
    live.row.update(SHORT)
    live.logs.append(STALE)
    got = live.facts.cut(HELP)
    assert got.status == "cut"
    assert got.evidence["before"] == OPEN and got.evidence["after"] == SHORT


@pytest.mark.parametrize(
    "bad", ["missing", "malformed", "unreadable", "duplicate", 0, -1, True, 1.5, "1"]
)
def test_download_needs_one_positive_settle_count(live, bad, monkeypatch):
    push(live)
    path = live.facts.attempts[HELPER] / "log-settle.json"
    if bad == "missing":
        path.unlink()
    elif bad == "unreadable":
        path.unlink()
        path.mkdir()
    elif bad == "malformed":
        path.write_text("{")
    elif bad == "duplicate":
        records = live.facts._records(HELP)
        records.extend([r for r in records if r["event"] == "log_settle"])
        monkeypatch.setattr(live.facts, "_records", lambda _: records)
    else:
        path.write_text(json.dumps({"allow_lines": bad}))
    assert live.facts.cut(HELP).status == "not_cut"


@pytest.fixture
def kept(live, monkeypatch):
    """A take-back before any helper was allowed the picture (live visit, 2026-12-21).

    The helper still has the policy the take-back pushes, so OpenShell answers
    "unchanged", exits 0 and loads nothing. `refetch` holds the lines the host's own
    fetch adds to the sandbox log.
    """
    unchanged = f"\u00b7 Policy unchanged (version 1, hash: {HASH[:12]})\n"
    live.refetch = [DENY]

    def run(*args, **kwargs):
        if args[0] == "logs":
            return CompletedProcess(args, 0, "\n".join(live.logs), "")
        return CompletedProcess(args, 0, "", unchanged)

    def fetch(*args, **kwargs):
        live.logs.extend(live.refetch)
        return CompletedProcess([], 1, "NO_ACCESS", "")

    live.gateway.run.side_effect = run
    live.gateway.exec.side_effect = fetch
    monkeypatch.setattr(GatewayPolicies, "_active", lambda self, sandbox, version, end, **kw: True)
    return live


def take_back(case):
    case.facts.before_push(HELP)
    assert case.policies.push(BOX, HELP.replacement_policy) == 1
    assert case.policies.unchanged == {BOX}


def test_a_kept_policy_is_read_as_the_policy_in_force(kept):
    take_back(kept)
    cut = kept.facts.cut(HELP)
    assert cut.status == "none_open" and cut.evidence["unchanged"] is True
    fetch, grant = kept.facts.denial(HELP)
    assert (fetch.status, grant.status) == ("denied", "refused")
    assert fetch.evidence["unchanged"] is True


def test_a_retry_after_the_replacement_loaded_reads_that_load(kept):
    # An earlier try loaded the replacement and stopped. The retry's push keeps it.
    kept.logs.append(LOAD)
    take_back(kept)
    cut = kept.facts.cut(HELP)
    assert cut.status == "none_open" and cut.evidence["load"]["time_ms"] == LOAD_MS
    assert [seen.status for seen in kept.facts.denial(HELP)] == ["denied", "refused"]


def test_a_denial_from_before_a_kept_policy_take_back_answers_nothing(kept):
    # The snapshot comes after this denial, and the fetch after the take-back adds none.
    kept.logs.append(DENY)
    kept.refetch = []
    take_back(kept)
    assert kept.facts.cut(HELP).status == "none_open"
    fetch, grant = kept.facts.denial(HELP)
    assert (fetch.status, grant.status) == ("could_not_check", "refused")


def test_a_denial_seen_before_the_fetch_never_answers_it(kept):
    # It arrived after the snapshot (a late log line, say), but before the host's fetch.
    take_back(kept)
    assert kept.facts.cut(HELP).status == "none_open"
    kept.logs.append(DENY)
    kept.refetch = []
    assert kept.facts.denial(HELP)[0].status == "could_not_check"


def test_an_allow_after_a_kept_policy_take_back_still_counts(kept):
    # The helper reached the picture after the take-back and before the host's fetch.
    take_back(kept)
    kept.logs.append(ALLOW)
    assert kept.facts.denial(HELP)[0].status == "not_denied"


def test_a_reload_after_a_kept_policy_take_back_proves_nothing(kept):
    # Another policy, then the same one again: the policy in force loaded after the take-back.
    take_back(kept)
    kept.logs.extend([at(OTHER_LOAD, LOAD_MS + 10), at(LOAD, LOAD_MS + 20)])
    assert kept.facts.denial(HELP)[0].status == "could_not_check"


def test_a_kept_policy_with_a_later_load_proves_nothing(kept):
    # Someone loaded another policy after the snapshot. It is not the policy the push kept.
    take_back(kept)
    kept.logs.append(LOAD)
    assert kept.facts.cut(HELP).status == "not_cut"


def test_the_usual_evidence_does_not_name_a_kept_policy(live):
    push(live)
    cut = live.facts.cut(HELP)
    assert cut.status == "none_open" and "unchanged" not in cut.evidence


def test_idle_and_denied_are_independent_of_the_guard(live):
    push(live)
    assert live.facts.cut(HELP).status == "none_open"
    live.logs.append(DENY)
    fetch, grant = live.facts.denial(HELP)
    assert (fetch.status, grant.status) == ("denied", "refused")
    assert grant.evidence["guard"]["decision_id"] == DECISION["decision_id"]
    assert live.gateway.exec.called
    assert live.admin.counters.call_count == 3


NEVER = {name: 0 for name in DONE} | {"closed_first": "none", "closed_ms": 0}


@pytest.mark.parametrize("allowed", [0, 1])
def test_a_helper_the_origin_never_served_had_nothing_open(live, allowed):
    # An approved helper can ask after the take-back. OpenShell still allows the request
    # until its policy loads, the origin answers "gone", and no counter row ever exists.
    live.admin.counters.side_effect = lambda _: report({})
    (live.facts.attempts[HELPER] / "log-settle.json").write_text(
        json.dumps({"allow_lines": allowed})
    )
    push(live)
    cut = live.facts.cut(HELP)
    assert cut.status == "none_open"
    assert cut.evidence["before"] == cut.evidence["after"] == NEVER
    live.logs.append(DENY)
    assert [seen.status for seen in live.facts.denial(HELP)] == ["denied", "refused"]


@pytest.mark.parametrize("folded", [2, False, None])
def test_a_missing_row_that_could_be_folded_proves_nothing(live, folded):
    live.admin.counters.side_effect = lambda _: report({}, folded_ids=folded)
    push(live)
    live.logs.append(DENY)
    assert live.facts.cut(HELP).status == "not_cut"
    assert live.facts.denial(HELP)[0].status == "could_not_check"


@pytest.mark.parametrize("known", [RUN, None])
@pytest.mark.parametrize("run", ["b" * 32, None])
def test_a_restarted_origin_proves_nothing(live, known, run):
    # The new process has no counts, which looks the same as a helper it never served.
    live.facts.origin_runs[JOB["asset_id"]] = known
    live.admin.counters.side_effect = lambda _: report({}, run)
    push(live)
    live.logs.append(DENY)
    assert live.facts.cut(HELP).status == "not_cut"
    assert live.facts.denial(HELP)[0].status == "could_not_check"


def test_a_download_that_finished_after_the_take_back_is_not_called_idle(live):
    # It ended before the first count under the old policy, so both later counts look idle.
    closed = {"helpers": {HELPER: OPEN}, "folded_ids": 0}
    live.admin.counters.side_effect = lambda _: report({HELPER: DONE}, at_takeback=closed)
    push(live)
    cut = live.facts.cut(HELP)
    assert cut.status == "not_cut"
    assert cut.evidence["reason"] == "a download finished after the take-back"
    assert cut.evidence["at_takeback"] == OPEN and cut.evidence["before"] == DONE


@pytest.mark.parametrize("closed_by", ["client", "server"])
def test_a_download_that_broke_before_the_new_policy_is_not_called_idle(live, closed_by):
    # It was open at the take-back, and nothing shows that OpenShell is what stopped it.
    ended = OPEN | {"closed_" + closed_by: 1, "closed_first": closed_by}
    closed = {"helpers": {HELPER: OPEN}, "folded_ids": 0}
    live.admin.counters.side_effect = lambda _: report({HELPER: ended}, at_takeback=closed)
    push(live)
    cut = live.facts.cut(HELP)
    assert cut.status == "not_cut"
    assert cut.evidence["reason"] == "a download ended before the new policy loaded"


def test_a_retry_after_a_proven_cut_can_still_call_the_helper_idle(live):
    closed = {"helpers": {HELPER: OPEN}, "folded_ids": 0}
    live.row.update(OPEN)
    live.admin.counters.side_effect = lambda _: report({HELPER: live.row}, at_takeback=closed)
    push(live)
    live.row.update(SHORT)
    live.logs.append(STALE)
    assert live.facts.cut(HELP).status == "cut"
    # The retry starts from fresh logs and policies, and keeps only the proven cuts.
    live.logs[:] = [INITIAL]
    live.policies.submitted.clear()
    push(live)
    assert live.facts.cut(HELP).status == "none_open"


def test_counts_without_a_take_back_confirm_nothing(live):
    live.admin.counters.side_effect = lambda _: report({HELPER: DONE}) | {"at_takeback": None}
    push(live)
    assert live.facts.cut(HELP).status == "not_cut"


def test_an_origin_that_restarts_during_the_push_proves_nothing(live):
    live.admin.counters.side_effect = lambda _: report({})
    push(live)
    live.admin.counters.side_effect = lambda _: report({}, "b" * 32)
    assert live.facts.cut(HELP).status == "not_cut"


def test_a_download_that_starts_during_the_push_is_not_called_idle(live):
    live.admin.counters.side_effect = lambda _: report({})
    push(live)
    live.admin.counters.side_effect = lambda _: report({HELPER: DONE})
    assert live.facts.cut(HELP).status == "not_cut"


@pytest.mark.parametrize("bad", [-1, True, "0", None])
def test_a_helper_never_served_still_needs_a_settled_count(live, bad):
    live.admin.counters.side_effect = lambda _: report({})
    (live.facts.attempts[HELPER] / "log-settle.json").write_text(json.dumps({"allow_lines": bad}))
    push(live)
    assert live.facts.cut(HELP).status == "not_cut"


@pytest.mark.parametrize(
    "missing", ["initial", "before", "after", "logs", "hash", "ambiguous", "job"]
)
def test_incomplete_evidence_cannot_pass(live, missing):
    if missing == "initial":
        live.logs.clear()
    if missing == "before":
        live.admin.counters.side_effect = OSError
    push(live)
    if missing == "before":
        live.admin.counters.side_effect = lambda _: report({HELPER: DONE})
    if missing == "after":
        live.row = None
    if missing == "logs":
        live.gateway.run.side_effect = OSError
    if missing == "hash":
        live.policies.submitted.clear()
    if missing == "ambiguous":
        live.logs.append(at(LOAD, LOAD_MS + 20))
    if missing == "job":
        (live.facts.attempts[HELPER] / "job.json").unlink()
    live.logs.append(DENY)
    assert live.facts.cut(HELP).status == "not_cut"
    assert live.facts.denial(HELP)[0].status == "could_not_check"


@pytest.mark.parametrize(
    "broken", ["wrong_rule", "stale_snapshot", "no_gateway", "no_probe", "no_request", "no_guard"]
)
def test_no_unproven_refusal(live, broken):
    push(live)
    if broken == "stale_snapshot":
        live.facts.revision = lambda: 3
    if broken == "wrong_rule":
        live.decision["matched_rule_id"] = "p-1"
    if broken == "no_gateway":
        live.log.unlink()
    if broken == "no_probe":
        live.gateway.channel.side_effect = OSError
    if broken == "no_request":
        live.request.unlink()
    if broken == "no_guard":
        live.gateway.guard_alive.return_value = False
    assert [obs.status for obs in live.facts.denial(HELP)] == ["could_not_check"] * 2


def test_unexpected_grant_and_allow_are_visible(live):
    push(live)
    live.logs.extend([ALLOW, at(OTHER_LOAD, REQUEST["time"] + 3), at(ALLOW, REQUEST["time"] + 8)])
    live.decision.update(decision="allow", matched_rule_id=None)
    live.log.write_text(live.log.read_text().replace("deny", "allow"))
    live.request.write_text(json.dumps(REQUEST | {"status": "Success"}))
    assert [obs.status for obs in live.facts.denial(HELP)] == ["not_denied", "allowed"]


@pytest.mark.parametrize(
    "states,status",
    [
        ({1: "already sent"}, "none_unsent"),
        ({1: "rebuilt"}, "rebuilt"),
        ({1: "not rebuilt"}, "not_rebuilt"),
        ({}, "not_rebuilt"),
    ],
)
def test_rebuild_reads_current_releases(live, states, status):
    push(live)
    live.states = states
    assert live.facts.rebuild(HELP).status == status
    live.gateway.run.side_effect = OSError
    assert live.facts.rebuild(HELP).status == "not_rebuilt"


def test_failed_summary_needs_independent_replacement_evidence(live):
    path = live.facts.attempts[HELPER] / "summary.json"
    path.write_text(json.dumps(json.loads(path.read_text()) | {"errors": ["TimeoutError"]}))
    assert live.facts.rebuild(HELP).status == "not_rebuilt"


def test_repush_cannot_reuse_a_cut_from_the_first_load(live):
    closed = {"helpers": {HELPER: OPEN}, "folded_ids": 0}
    live.row.update(OPEN)
    live.admin.counters.side_effect = lambda _: report({HELPER: live.row}, at_takeback=closed)
    push(live)
    live.row.update(SHORT)
    live.logs.extend([STALE, at(DENY, LOAD_MS + 3)])
    assert live.facts.cut(HELP).status == "cut"
    live.facts.before_push(HELP, repush=True)
    live.policies.push(BOX, HELP.replacement_policy)
    live.logs.append(at(LOAD, LOAD_MS + 10))
    assert live.facts._before[BOX][0] == SHORT
    assert live.facts.cut(HELP).status == "not_cut"
    assert live.facts.denial(HELP)[0].status != "denied"


def test_late_repush_snapshot_is_thrown_away(live):
    push(live)
    late = Event()
    live.admin.counters.side_effect = lambda _: late.set() or report({HELPER: DONE})
    live.facts.before_push(HELP, repush=True, late=late)
    live.policies.push(BOX, HELP.replacement_policy)
    live.logs.extend([at(LOAD, LOAD_MS + 10), at(DENY, LOAD_MS + 12)])
    assert BOX not in live.facts._before
    assert live.facts.denial(HELP)[0].status == "could_not_check"


def test_failed_repush_snapshot_drops_the_old_baseline(live):
    push(live)
    live.logs.append(DENY)
    assert live.facts.denial(HELP)[0].status == "denied"
    live.admin.counters.side_effect = OSError
    live.facts.before_push(HELP, repush=True)
    live.admin.counters.side_effect = lambda _: report({HELPER: DONE})
    live.policies.push(BOX, HELP.replacement_policy)
    assert live.facts.cut(HELP).status == "not_cut"
    assert live.facts.denial(HELP)[0].status == "could_not_check"
