"""LP14: the take-back runs in causal order, and the order is checked from its own events."""

from __future__ import annotations

import json
import subprocess
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path

import pytest

from services.broker import settle as st
from services.broker import takeback as tb
from services.guard.gen import openshell_pb2 as osh
from services.guard.gen import sandbox_pb2 as sb
from services.ledger.ledger import Denied, Ledger

ASSET = "ab" * 32  # the picture's SHA-256, the ledger key
ORIGIN = "drawing-1"  # the origin's id for the same picture
HOST = "pictures.example.test"
PATH = "/p/drawing-1"
WORKER = "/usr/local/libexec/say-uncheese/card-worker"
RULE = dict(host=HOST, port=443, method="GET", path=PATH, binary=WORKER)


def picture_rule() -> sb.NetworkPolicyRule:
    rule = sb.NetworkPolicyRule(name="picture", binaries=[{"path": WORKER}])
    ep = rule.endpoints.add(
        host=HOST, port=443, protocol="rest", enforcement=sb.NETWORK_ENFORCEMENT_MODE_ENFORCE
    )
    ep.rules.add().allow.CopyFrom(sb.L7Allow(method="GET", path=PATH))
    return rule


class FakePolicies:
    """A gateway whose helpers hold the picture rule until a replacement is pushed."""

    def __init__(self, sandboxes, keep_rule_after_push=()):
        self.policy = {}
        for name in sandboxes:
            p = sb.SandboxPolicy(version=1)
            p.network_policies["picture"].CopyFrom(picture_rule())
            self.policy[name] = p
        self.keep = set(keep_rule_after_push)
        self.pushes = []
        self.submitted = {}
        self.unchanged = set()
        self.fail_push = None
        self.stale = set()
        self.problem = {}

    def push(self, sandbox, policy_path, *, timeout=120):
        assert timeout > 0
        if self.fail_push:
            raise self.fail_push
        self.pushes.append((sandbox, Path(policy_path).name))
        new = sb.SandboxPolicy(version=self.policy[sandbox].version + 1)
        if sandbox in self.keep:
            new.network_policies["picture"].CopyFrom(picture_rule())
        self.policy[sandbox] = new
        self.submitted[sandbox] = (new.version, f"{new.version:012x}")
        return new.version

    def effective(self, sandbox, *, timeout=20):
        assert timeout > 0
        version = self.policy[sandbox].version - (1 if sandbox in self.stale else 0)
        return tb.Readback(version, self.policy[sandbox], self.problem.get(sandbox))


class FakePicture:
    def __init__(self, log):
        self.log = log
        self.fail_takeback = 0

    def takeback(self, asset_id):
        if self.fail_takeback:
            self.fail_takeback -= 1
            raise ConnectionError("origin unreachable")
        self.log.append(("origin.takeback", asset_id))

    def purge(self, asset_id, *, timeout):
        assert timeout > 0
        self.log.append(("origin.purge", asset_id))


class FakeFacts:
    def __init__(self, log, cut=True, fetch="denied", regrant="refused", rebuilt=True):
        self.log = log
        self.cut_ok, self.fetch, self.regrant, self.rebuilt = cut, fetch, regrant, rebuilt

    def before_push(self, helper):
        self.log.append(("fact.before_push", helper.helper_id))

    def cut(self, helper):
        self.log.append(("fact.cut", helper.helper_id))
        if self.cut_ok:
            return tb.Observation("cut", {"helper_bytes": 100, "origin_bytes": 100})
        return tb.Observation("not_cut", {"reason": "no_download_open"})

    def denial(self, helper):
        self.log.append(("fact.denial", helper.helper_id))
        return (
            tb.Observation(self.fetch, {"origin_new_requests": 0}),
            tb.Observation(self.regrant, {"decision_id": "d-1"}),
        )

    def rebuild(self, helper):
        self.log.append(("fact.rebuild", helper.helper_id))
        if self.rebuilt:
            return tb.Observation("rebuilt", {"pixel_equal": True})
        return tb.Observation("not_rebuilt", {"reason": "renderer failed"})


class FakeQuarantine:
    """Settles every helper at once, unless told which sandboxes cannot settle."""

    def __init__(self, stuck=(), late=None, version=0):
        self.version = version
        self.stuck = set(stuck)
        self.late = dict(late or {})  # sandbox -> reason the final check returns
        self.calls = []
        self.floors = []
        self.final = []

    def final_check(self, sandbox, rules, floor=0, *, timeout):
        self.final.append((sandbox, floor))
        return self.late.get(sandbox)

    def settle(self, sandbox, policy_path, rules, record, floor=0):
        self.calls.append(sandbox)
        self.floors.append((sandbox, floor))
        if sandbox in self.stuck:
            record("quarantine.could_not_settle", reason="out of time")
            return "could_not_settle"
        record("quarantine.settled", version=max(self.version, floor), repushes=0)
        return "settled"


@pytest.fixture
def ledger(tmp_path):
    with closing(Ledger(tmp_path / "work.sqlite")) as db:
        db.grant(ASSET)
        yield db


def helpers(tmp_path, n=2):
    base = tmp_path / "helper.base.yaml"
    base.write_text("version: 1\n")
    return [tb.HelperBinding(f"helper-{i}", f"sb-{i}", base) for i in range(n)]


def make(tmp_path, ledger, hs, **kw):
    log = []
    policies = kw.pop("policies", None) or FakePolicies([h.sandbox for h in hs])
    run = tb.TakeBack(
        workshop_id=kw.pop("workshop", "w-test"),
        ledger=ledger,
        picture=FakePicture(log),
        policies=policies,
        facts=kw.pop("facts", None) or FakeFacts(log),
        guard_alive=kw.pop("guard_alive", lambda: True),
        evidence=kw.pop("evidence", tmp_path / "takeback"),
        quarantine=kw.pop("quarantine", None) or FakeQuarantine(),
    )
    return run, log, policies


def names(report):
    return [e["event"] for e in report.events]


def test_seven_steps_run_in_causal_order(tmp_path, ledger):
    hs = helpers(tmp_path)
    run, log, policies = make(tmp_path, ledger, hs)
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.changed and report.status == "complete"
    assert tb.check_order(report.events, [h.helper_id for h in hs]) == []
    ev = names(report)
    assert ev[0] == "takeback.committed" and ev[-1] == "receipt.ready"
    assert ev.index("picture.purged") > max(
        i for i, e in enumerate(ev) if e in ("card.rebuilt", "card.not_rebuilt")
    )
    # Nothing was deleted or pushed before the ledger and the origin had both moved.
    assert log[0] == ("origin.takeback", ORIGIN) and log[-1] == ("origin.purge", ORIGIN)
    assert sorted(policies.pushes) == [(h.sandbox, "helper.base.yaml") for h in hs]
    saved = [json.loads(x) for x in (tmp_path / "takeback/events.jsonl").read_text().splitlines()]
    assert [e["event"] for e in saved] == ev
    assert all(e["asset"] == ASSET and e["revision"] == report.revision for e in saved)
    pairs = {h.helper_id: h.sandbox for h in hs}
    assert saved[0]["bindings"] == pairs
    (path,) = (tmp_path / "takeback/bindings").glob("*.json")
    kept = json.loads(path.read_text())
    assert (kept["asset"], kept["revision"]) == (ASSET, report.revision)
    assert kept["bindings"] == [[helper, sandbox] for helper, sandbox in sorted(pairs.items())]


def test_each_step_is_reported_once_it_is_saved_and_a_bad_listener_stops_nothing(tmp_path, ledger):
    hs = helpers(tmp_path)
    run, _, _ = make(tmp_path, ledger, hs)
    heard = []

    def listen(row):
        saved = (tmp_path / "takeback/events.jsonl").read_text().splitlines()
        heard.append((row["event"], json.loads(saved[-1])["event"], len(saved)))
        row.get("bindings", {}).clear()
        row.clear()
        raise RuntimeError("the page went away")

    run.on_event = listen
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "complete"
    assert heard == [(name, name, i) for i, name in enumerate(names(report), 1)]
    assert report.events[0]["bindings"] == {h.helper_id: h.sandbox for h in hs}


def test_the_ledger_commit_also_arms_the_guard(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    run, _, _ = make(tmp_path, ledger, hs)
    run.run(ASSET, ORIGIN, RULE, hs)
    (row,) = ledger.list_withdrawn()
    assert (row["host"], row["port"], row["method"], row["path"]) == (HOST, 443, "GET", PATH)


@pytest.mark.parametrize("step", ["picture.purged", "sandbox.destroyed"])
def test_a_deletion_before_the_three_facts_fails_the_order(step):
    events = [
        {"event": "takeback.committed"},
        {"event": "policy.loaded", "helper": "a"},
        {"event": "policy.clean", "helper": "a"},
        {"event": "quarantine.settled", "helper": "a"},
        {"event": "download.cut", "helper": "a"},
        {"event": step},
        {"event": "fetch.denied", "helper": "a"},
        {"event": "regrant.refused", "helper": "a"},
        {"event": "card.rebuilt", "helper": "a"},
        {"event": "receipt.ready"},
    ]
    if step == "picture.purged":
        events.insert(5, {"event": "picture.purging"})
    # The readback was clean, so only the facts rule can flag this deletion.
    assert tb.check_order(events, ["a"]) == [f"{step} came before every helper's three facts"]


def test_a_fact_before_its_policy_load_fails_the_order():
    events = [
        {"event": "takeback.committed"},
        {"event": "download.cut", "helper": "a"},
        {"event": "policy.loaded", "helper": "a"},
        {"event": "fetch.denied", "helper": "a"},
        {"event": "regrant.refused", "helper": "a"},
        {"event": "card.rebuilt", "helper": "a"},
        {"event": "receipt.ready"},
    ]
    assert tb.check_order(events, ["a"])


def test_a_purge_before_every_helper_has_its_facts_fails_the_order():
    attempt = [
        {"event": "takeback.committed"},
        {"event": "policy.loaded", "helper": "a"},
        {"event": "policy.clean", "helper": "a"},
        {"event": "picture.purged"},
    ]
    problems = tb.order_problems(attempt, ["a"], finished=False)
    assert "picture.purged came before every helper's three facts" in problems


def test_run_is_the_only_way_to_change_the_record():
    # Round 3: a direct commit, cut, gather or purge could write between run()'s steps.
    for name in ("commit", "cut", "gather", "purge"):
        assert not hasattr(tb.TakeBack, name), name


def test_a_second_take_back_changes_nothing(tmp_path, ledger):
    hs = helpers(tmp_path)
    run, log, policies = make(tmp_path, ledger, hs)
    run.run(ASSET, ORIGIN, RULE, hs)
    before = (log.count(("origin.purge", ORIGIN)), len(policies.pushes))
    again = run.run(ASSET, ORIGIN, RULE, hs)
    assert not again.changed and again.status == "already_taken_back"
    assert names(again) == ["takeback.repeat"]
    # Closing the origin again is idempotent; nothing is pushed or deleted.
    assert (log.count(("origin.purge", ORIGIN)), len(policies.pushes)) == before


def test_a_crash_after_the_commit_leaves_nothing_releasable(tmp_path, ledger):
    rev = ledger.revision
    version = ledger.queue("card-1", [ASSET], rev)
    ledger.render(version, lambda _inputs: b"card with picture")
    hs = helpers(tmp_path, 1)
    policies = FakePolicies([h.sandbox for h in hs])
    policies.fail_push = RuntimeError("gateway went away")
    run, _, _ = make(tmp_path, ledger, hs, policies=policies)
    with pytest.raises(RuntimeError):
        run.run(ASSET, ORIGIN, RULE, hs)
    with pytest.raises(Denied):
        ledger.authorize(version, rev)
    assert ledger.list_withdrawn()  # the guard is armed even though the push failed
    events = [json.loads(x) for x in (tmp_path / "takeback/events.jsonl").read_text().splitlines()]
    assert [e["event"] for e in events] == [
        "takeback.committed",
        "origin.closed_to_new_requests",
        "takeback.interrupted",
    ]


def test_a_rule_left_after_the_push_is_reported_not_hidden(tmp_path, ledger):
    hs = helpers(tmp_path)
    policies = FakePolicies([h.sandbox for h in hs], keep_rule_after_push=[hs[1].sandbox])
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "incomplete"
    bad = [e for e in report.events if e["event"] == "policy.still_grants"]
    assert [e["helper"] for e in bad] == ["helper-1"]
    # Deletion waits: the picture stays at the origin for a person to look at.
    assert ("origin.purge", ORIGIN) not in log


@pytest.mark.parametrize("guard_alive", [lambda: False, lambda: (_ for _ in ()).throw(OSError())])
def test_guard_down_gives_could_not_check(tmp_path, ledger, guard_alive):
    hs = helpers(tmp_path, 1)
    run, _, _ = make(tmp_path, ledger, hs, guard_alive=guard_alive)
    report = run.run(ASSET, ORIGIN, RULE, hs)
    regrant = [e for e in report.events if e["event"].startswith("regrant.")]
    assert [e["event"] for e in regrant] == ["regrant.could_not_check"]
    assert report.status == "incomplete"


def test_failed_facts_are_recorded_as_observed(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    facts = FakeFacts([], cut=False, fetch="not_denied", regrant="allowed", rebuilt=False)
    run, log, _ = make(tmp_path, ledger, hs, facts=facts)
    report = run.run(ASSET, ORIGIN, RULE, hs)
    ev = names(report)
    for name in ("download.not_cut", "fetch.not_denied", "regrant.allowed", "card.not_rebuilt"):
        assert name in ev
    assert report.status == "incomplete"
    assert tb.check_order(report.events, ["helper-0"]) == []
    assert ("origin.purge", ORIGIN) not in log


def test_an_unknown_observation_status_is_refused(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    facts = FakeFacts([], fetch="maybe")
    run, _, _ = make(tmp_path, ledger, hs, facts=facts)
    with pytest.raises(ValueError):
        run.run(ASSET, ORIGIN, RULE, hs)


def test_a_stale_readback_holds_the_deletion(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    policies = FakePolicies([h.sandbox for h in hs])
    policies.stale.add(hs[0].sandbox)
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "incomplete"
    assert "policy.readback_stale" in names(report)
    assert ("origin.purge", ORIGIN) not in log


def test_an_endpoint_the_matcher_cannot_inspect_counts_as_still_granted():
    policy = sb.SandboxPolicy(version=2)
    odd = sb.NetworkPolicyRule(name="odd")
    odd.endpoints.add(host="", port=443)  # no host: the matcher refuses to judge it
    policy.network_policies["odd"].CopyFrom(odd)
    assert tb.still_granted(policy, RULE) == ["odd"]
    assert tb.still_granted(sb.SandboxPolicy(version=2), RULE) == []


# The two lines `openshell policy set --wait` printed in the SP02 spike
# (research/bringup/two-policies/policy-set-a.txt).
SET_OUTPUT = (
    "\u2713 Policy version 2 submitted (hash: edceea09edc6)\n"
    "\u2713 Policy version 2 loaded (active version: 2)\n"
)


class FakeGateway:
    def __init__(self, stdout, version=3, active=(), revision=None):
        self.stdout, self.calls, self.requests, self.waits = stdout, [], [], []
        self.version = version
        self.active = list(active)  # one active version per status read; the last one stays
        self.revision = revision  # the revision a status read names; None names the one asked

    def run(self, *args, timeout=120.0, **kw):
        self.calls.append(args)
        return subprocess.CompletedProcess(args, 0, self.stdout, "")

    def channel(self):
        gateway = self

        class Channel:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def unary_unary(self, path, request_serializer=None, response_deserializer=None, **kw):
                def call(request, timeout=None, **kw):
                    gateway.requests.append((path, request))
                    if path.endswith("/GetSandboxPolicyStatus"):
                        gateway.waits.append(timeout)
                        active = gateway.active.pop(0) if gateway.active[1:] else gateway.active[0]
                        reply = osh.GetSandboxPolicyStatusResponse(active_version=active)
                        reply.revision.version = (
                            request.version if gateway.revision is None else gateway.revision
                        )
                        return reply
                    reply = sb.GetSandboxConfigResponse(
                        version=gateway.version,
                        configuration_admitted=True,
                        policy_source=sb.POLICY_SOURCE_SANDBOX,
                    )
                    reply.policy.network_policies["picture"].CopyFrom(picture_rule())
                    return reply

                return call

            def unary_stream(self, *a, **kw):
                return lambda *a, **kw: iter(())

            stream_unary = stream_stream = unary_stream

        return Channel()


def test_push_returns_the_loaded_version(tmp_path):
    gw = FakeGateway(SET_OUTPUT)
    assert tb.GatewayPolicies(gw).push("sb-0", tmp_path / "p.yaml") == 2
    assert gw.calls == [
        ("policy", "set", "sb-0", "--policy", str(tmp_path / "p.yaml"), "--yes", "--wait")
    ]


def test_push_accepts_the_confirmation_on_stderr(tmp_path):
    # OpenShell 0.1.12 writes both lines to stderr and nothing to stdout (OS04 live run,
    # 2026-12-18; the SP02 capture had joined the two streams).
    gw = FakeGateway("")
    gw.run = lambda *a, **kw: subprocess.CompletedProcess(a, 0, "", SET_OUTPUT)
    assert tb.GatewayPolicies(gw).push("sb-0", tmp_path / "p.yaml") == 2


# The gateway marks a version loaded before it moves the active version. The CLI read the
# status between those two writes and stopped (live run, 2026-12-20).
EARLY = (
    "\u2713 Policy version 3 submitted (hash: 41b3ac09213d)\n"
    "\u2713 Policy version 3 loaded (active version: 2)\n"
)


@pytest.mark.parametrize("active", [(3,), (2, 2, 3), (2, 4)])
def test_push_asks_again_when_the_active_version_is_one_write_behind(tmp_path, active):
    gw = FakeGateway(EARLY, active=active)
    policies = tb.GatewayPolicies(gw, workspace="w1")
    assert policies.push("sb-0", tmp_path / "p.yaml") == 3
    assert policies.submitted == {"sb-0": (3, "41b3ac09213d")}
    assert len(gw.calls) == 1  # the policy itself is sent once
    assert len(gw.requests) == len(active)
    path, request = gw.requests[0]
    assert path.endswith("/GetSandboxPolicyStatus")
    assert (request.sandbox, request.version) == ("sb-0", 3)
    assert request.workspace_scope.workspace == "w1"


def test_push_fails_when_the_active_version_never_moves(tmp_path, monkeypatch):
    monkeypatch.setattr(tb, "ACTIVE_WAIT", 0.2)
    gw = FakeGateway(EARLY, active=(2,))
    policies = tb.GatewayPolicies(gw)
    with pytest.raises(subprocess.CalledProcessError):
        policies.push("sb-0", tmp_path / "p.yaml")
    assert len(gw.requests) > 1
    assert policies.submitted == {}


def test_push_asks_again_only_inside_the_time_its_caller_gave(tmp_path):
    gw = FakeGateway(EARLY, active=(2,))
    started = time.monotonic()
    with pytest.raises(subprocess.CalledProcessError):
        tb.GatewayPolicies(gw).push("sb-0", tmp_path / "p.yaml", timeout=0.3)
    assert time.monotonic() - started < tb.ACTIVE_WAIT / 2
    assert gw.waits and all(0 < wait <= 0.3 for wait in gw.waits)


def test_push_without_a_loaded_line_is_an_error(tmp_path):
    gw = FakeGateway("\u2713 Policy version 2 submitted (hash: edceea09edc6)\n")
    with pytest.raises(subprocess.CalledProcessError):
        tb.GatewayPolicies(gw).push("sb-0", tmp_path / "p.yaml")


# A take-back seconds after consent, before any helper asked for the picture: the
# sandbox already holds the replacement, so OpenShell 0.1.12 prints this line, exits 0
# and waits for nothing (openshell-cli run.rs, live visit 2026-12-21 02:56).
UNCHANGED = "\u00b7 Policy unchanged (version 1, hash: 2f463015df1a)\n"


@pytest.mark.parametrize("active", [(1,), (0, 1)])
def test_push_accepts_a_policy_the_sandbox_already_holds(tmp_path, active):
    gw = FakeGateway("")
    gw.active = list(active)
    gw.run = lambda *a, **kw: subprocess.CompletedProcess(a, 0, "", UNCHANGED)
    policies = tb.GatewayPolicies(gw, workspace="w1")
    assert policies.push("sb-0", tmp_path / "p.yaml") == 1
    assert policies.submitted == {"sb-0": (1, "2f463015df1a")}
    # The evidence reads the policy in force, since no load follows this answer.
    assert policies.unchanged == {"sb-0"}
    # Unchanged is not proof the version is active yet: the gateway is asked.
    path, request = gw.requests[0]
    assert path.endswith("/GetSandboxPolicyStatus")
    assert (request.sandbox, request.version) == ("sb-0", 1)
    # A later push that loads a new policy is read the usual way again.
    gw.run = lambda *a, **kw: subprocess.CompletedProcess(a, 0, "", SET_OUTPUT)
    assert policies.push("sb-0", tmp_path / "p.yaml") == 2
    assert policies.unchanged == set()


def test_push_of_an_unchanged_policy_that_never_becomes_active_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(tb, "ACTIVE_WAIT", 0.2)
    gw = FakeGateway("", active=(0,))
    gw.run = lambda *a, **kw: subprocess.CompletedProcess(a, 0, "", UNCHANGED)
    policies = tb.GatewayPolicies(gw)
    with pytest.raises(subprocess.CalledProcessError):
        policies.push("sb-0", tmp_path / "p.yaml")
    assert policies.submitted == {} and policies.unchanged == set()


@pytest.mark.parametrize("revision", [None, 2])
def test_push_of_an_unchanged_policy_behind_a_newer_active_one_is_an_error(tmp_path, revision):
    # OpenShell kept version 1, yet version 2 is active: the kept policy is not in force.
    # The answer is final at once, even when the status read names another revision.
    gw = FakeGateway("", active=(2,), revision=revision)
    gw.run = lambda *a, **kw: subprocess.CompletedProcess(a, 0, "", UNCHANGED)
    policies = tb.GatewayPolicies(gw)
    with pytest.raises(subprocess.CalledProcessError):
        policies.push("sb-0", tmp_path / "p.yaml")
    assert policies.submitted == {} and policies.unchanged == set()
    assert len(gw.waits) == 1


@pytest.mark.parametrize(
    "output",
    [
        # Two answers for one push, or an unchanged line beside a load, are not one answer.
        UNCHANGED + "\u00b7 Policy unchanged (version 2, hash: 2f463015df1a)\n",
        UNCHANGED + "\u2713 Policy version 1 loaded (active version: 1)\n",
        UNCHANGED + "\u2713 Policy version 1 submitted (hash: 2f463015df1a)\n",
        # The same answer twice is still not one answer.
        UNCHANGED + UNCHANGED,
        # Only the whole line counts.
        "error: Policy unchanged (version 1, hash: 2f463015df1a) was expected\n",
    ],
)
def test_push_refuses_an_unclear_unchanged_answer(tmp_path, output):
    gw = FakeGateway("", active=(1,))
    gw.run = lambda *a, **kw: subprocess.CompletedProcess(a, 0, "", output)
    policies = tb.GatewayPolicies(gw)
    with pytest.raises(subprocess.CalledProcessError):
        policies.push("sb-0", tmp_path / "p.yaml")
    assert policies.unchanged == set()


def test_push_refuses_an_unchanged_answer_from_a_failed_command(tmp_path):
    gw = FakeGateway("", active=(1,))
    gw.run = lambda *a, **kw: subprocess.CompletedProcess(a, 1, "", UNCHANGED)
    with pytest.raises(subprocess.CalledProcessError):
        tb.GatewayPolicies(gw).push("sb-0", tmp_path / "p.yaml")


def test_a_kept_policy_is_named_on_its_load_notice(tmp_path, ledger):
    # A helper that was never allowed the picture keeps its policy (live visit, 2026-12-21).
    hs = helpers(tmp_path)
    policies = FakePolicies([h.sandbox for h in hs])
    push = policies.push

    def keep(sandbox, policy_path, *, timeout=120):
        version = push(sandbox, policy_path, timeout=timeout)
        if sandbox == hs[0].sandbox:
            policies.unchanged.add(sandbox)
        return version

    policies.push = keep
    run, _, _ = make(tmp_path, ledger, hs, policies=policies)
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "complete"
    loads = {e["helper"]: e for e in report.events if e["event"] == "policy.loaded"}
    assert loads[hs[0].helper_id]["unchanged"] is True
    assert "unchanged" not in loads[hs[1].helper_id]


def test_effective_reads_the_version_and_policy_of_the_named_sandbox():
    gw = FakeGateway(SET_OUTPUT, version=4)
    got = tb.GatewayPolicies(gw, workspace="w1").effective("sb-0")
    assert got.version == 4 and got.problem is None
    assert tb.still_granted(got.policy, RULE) == ["picture"]
    ((path, request),) = gw.requests
    assert path.endswith("/GetSandboxConfig")
    assert (request.name, request.workspace_scope.workspace) == ("sb-0", "w1")


def saved(tmp_path):
    rows = []
    for line in (tmp_path / "takeback/events.jsonl").read_text().splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue  # a torn line a test planted
    return rows


def test_a_retry_after_a_crash_resumes_and_finishes(tmp_path, ledger):
    hs = helpers(tmp_path)
    policies = FakePolicies([h.sandbox for h in hs])
    policies.fail_push = RuntimeError("gateway went away")
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    with pytest.raises(RuntimeError):
        run.run(ASSET, ORIGIN, RULE, hs)
    policies.fail_push = None
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.changed and report.status == "complete"
    assert sorted(policies.pushes) == [(h.sandbox, "helper.base.yaml") for h in hs]
    assert log.count(("origin.takeback", ORIGIN)) == 2 and log[-1] == ("origin.purge", ORIGIN)
    events = saved(tmp_path)
    assert "takeback.resumed" in [e["event"] for e in events]
    assert tb.check_order(events, [h.helper_id for h in hs]) == []


def test_a_crash_before_the_origin_closed_is_repaired_on_retry(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    run, log, _ = make(tmp_path, ledger, hs)
    run.picture.fail_takeback = 1
    with pytest.raises(ConnectionError):
        run.run(ASSET, ORIGIN, RULE, hs)
    assert ledger.list_withdrawn() and ("origin.takeback", ORIGIN) not in log
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "complete" and log[0] == ("origin.takeback", ORIGIN)


def test_an_incomplete_take_back_runs_again_on_retry(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    policies = FakePolicies([h.sandbox for h in hs], keep_rule_after_push=[hs[0].sandbox])
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    assert run.run(ASSET, ORIGIN, RULE, hs).status == "incomplete"
    policies.keep.clear()
    again = run.run(ASSET, ORIGIN, RULE, hs)
    assert again.changed and again.status == "complete"
    assert ("origin.purge", ORIGIN) in log


def test_a_crash_after_the_purge_does_not_block_the_retry(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    run, log, _ = make(tmp_path, ledger, hs)
    real = run._event

    def crash_on_receipt(name, **fields):
        if name == "receipt.ready":
            raise OSError("disk full")
        return real(name, **fields)

    run._event = crash_on_receipt
    with pytest.raises(OSError):
        run.run(ASSET, ORIGIN, RULE, hs)
    run._event = real
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "complete"
    assert tb.check_order(saved(tmp_path), ["helper-0"]) == []


def test_a_new_withdrawal_after_a_restore_starts_its_own_record(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    run, log, policies = make(tmp_path, ledger, hs)
    first = run.run(ASSET, ORIGIN, RULE, hs)
    ledger.restore(ASSET, first.revision)
    second = run.run(ASSET, ORIGIN, RULE, hs)
    assert second.changed and second.status == "complete"
    assert second.revision > first.revision
    assert [e["revision"] for e in second.events] == [second.revision] * len(second.events)
    assert len(policies.pushes) == 2


def test_an_old_complete_receipt_never_finishes_a_new_withdrawal(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    policies = FakePolicies([h.sandbox for h in hs])
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    first = run.run(ASSET, ORIGIN, RULE, hs)
    assert first.status == "complete"
    ledger.restore(ASSET, first.revision)
    policies.fail_push = RuntimeError("gateway went away")
    with pytest.raises(RuntimeError):
        run.run(ASSET, ORIGIN, RULE, hs)
    policies.fail_push = None
    retry = run.run(ASSET, ORIGIN, RULE, hs)
    assert retry.changed and retry.status == "complete"
    assert len(policies.pushes) == 2


# --- Codex review round 1 on PR 21 -------------------------------------------------


def test_a_receipt_for_fewer_helpers_never_finishes_a_larger_retry(tmp_path, ledger):
    hs = helpers(tmp_path)
    policies = FakePolicies([h.sandbox for h in hs], keep_rule_after_push=[hs[1].sandbox])
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    assert run.run(ASSET, ORIGIN, RULE, hs).status == "incomplete"
    with pytest.raises(ValueError, match="helper-1 in sb-1"):
        run.run(ASSET, ORIGIN, RULE, hs[:1])
    assert ("origin.purge", ORIGIN) not in log
    again = run.run(ASSET, ORIGIN, RULE, hs)
    assert again.changed and again.status == "incomplete"
    assert [e["helper"] for e in again.events if e["event"] == "policy.still_grants"][-1] == (
        "helper-1"
    )


def test_another_assets_receipt_in_the_same_folder_never_finishes_this_one(tmp_path, ledger):
    folder = tmp_path / "shared"
    hs = helpers(tmp_path, 1)
    first, _, _ = make(tmp_path, ledger, hs, evidence=folder)
    assert first.run(ASSET, ORIGIN, RULE, hs).status == "complete"
    other_asset = "cd" * 32
    with closing(Ledger(tmp_path / "other.sqlite")) as other:
        other.grant(other_asset)
        policies = FakePolicies([h.sandbox for h in hs])
        policies.fail_push = RuntimeError("gateway went away")
        second, log, _ = make(tmp_path, other, hs, policies=policies, evidence=folder)
        with pytest.raises(RuntimeError):
            second.run(other_asset, "other-origin", RULE, hs)
        policies.fail_push = None
        retry = second.run(other_asset, "other-origin", RULE, hs)
    assert retry.changed and retry.status == "complete"
    assert log.count(("origin.takeback", "other-origin")) == 2


def test_another_workshops_receipt_in_the_same_folder_never_finishes_this_one(tmp_path, ledger):
    folder = tmp_path / "shared"
    hs = helpers(tmp_path, 1)
    first, _, _ = make(tmp_path, ledger, hs, evidence=folder, workshop="w-a")
    assert first.run(ASSET, ORIGIN, RULE, hs).status == "complete"
    second, log, _ = make(tmp_path, ledger, hs, evidence=folder, workshop="w-b")
    again = second.run(ASSET, ORIGIN, RULE, hs)
    assert again.changed and again.status == "complete"


def test_observation_evidence_cannot_forge_a_receipt(tmp_path, ledger):
    hs = helpers(tmp_path, 1)

    class Forging(FakeFacts):
        def cut(self, helper):
            forged = {"event": "receipt.ready", "status": "complete", "revision": 999}
            return tb.Observation("cut", forged)

        def denial(self, helper):
            raise RuntimeError("helper went away")

    run, log, policies = make(tmp_path, ledger, hs, facts=Forging([]))
    with pytest.raises(RuntimeError):
        run.run(ASSET, ORIGIN, RULE, hs)
    cut = [e for e in saved(tmp_path) if e["event"] == "download.cut"]
    assert cut[0]["evidence"]["event"] == "receipt.ready"  # kept, but only as evidence
    run.facts = FakeFacts([])
    again = run.run(ASSET, ORIGIN, RULE, hs)
    assert again.changed and again.status == "complete"
    assert len(policies.pushes) == 2


def test_reserved_fields_are_refused(tmp_path, ledger):
    run, _, _ = make(tmp_path, ledger, helpers(tmp_path, 1))
    with pytest.raises(ValueError, match="reserved"):
        run._event("policy.loaded", revision=999)


def test_two_runs_on_one_record_take_turns(tmp_path, ledger):
    import threading

    hs = helpers(tmp_path, 1)
    entered, release = threading.Event(), threading.Event()
    policies = FakePolicies([h.sandbox for h in hs])
    results, errors = {}, []

    class Slow(FakeFacts):
        def cut(self, helper):
            entered.set()
            assert release.wait(10)
            return super().cut(helper)

    def attempt(key, facts):
        # SQLite connections stay in their own thread: each run opens the same file.
        try:
            with closing(Ledger(tmp_path / "work.sqlite")) as own:
                run, _, _ = make(tmp_path, own, hs, policies=policies, facts=facts)
                results[key] = run.run(ASSET, ORIGIN, RULE, hs)
        except Exception as exc:  # noqa: BLE001 - surfaced by the assert below
            errors.append(exc)

    a = threading.Thread(target=attempt, args=("a", Slow([])))
    a.start()
    assert entered.wait(10), errors
    b = threading.Thread(target=attempt, args=("b", FakeFacts([])))
    b.start()
    b.join(0.5)
    assert b.is_alive()  # waiting for the first run's lock
    assert len(policies.pushes) == 1
    release.set()
    a.join(10)
    b.join(10)
    assert not errors
    assert results["a"].status == "complete"
    assert results["b"].status == "already_taken_back"


def test_an_unreadable_line_never_blocks_a_retry(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    policies = FakePolicies([h.sandbox for h in hs])
    policies.fail_push = RuntimeError("gateway went away")
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    with pytest.raises(RuntimeError):
        run.run(ASSET, ORIGIN, RULE, hs)
    with (tmp_path / "takeback/events.jsonl").open("a") as f:
        f.write('{"event":"takeback.committed","revision":\n[1, 2]\n')
    policies.fail_push = None
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "complete"
    (bad,) = [e for e in report.events if e["event"] == "record.unreadable_lines"]
    assert bad["count"] == 2


def test_a_failed_record_write_still_closes_the_origin(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    run, log, _ = make(tmp_path, ledger, hs)

    saved = run._saved
    reads = []

    def read(revision):
        assert log == [("origin.takeback", ORIGIN)]
        reads.append(revision)
        return saved(revision)

    run._saved = read

    def broken(name, **fields):
        raise OSError("disk full")

    run._event = broken
    with pytest.raises(OSError):
        run.run(ASSET, ORIGIN, RULE, hs)
    assert log == [("origin.takeback", ORIGIN)]
    assert reads == [ledger.revision]


@pytest.mark.parametrize(
    "stdout,stderr",
    [
        ("Expected Policy version 7 loaded but timed out\n", ""),
        ("Policy version 7 ", "loaded (active version: 7)"),
        ("\u2713 Policy version 7 loaded (active version: 6)\n", ""),
        ("", "Expected Policy version 7 loaded but timed out\n"),
        ("", "\u2713 Policy version 7 loaded (active version: 6)\n"),
        ("Error: wanted 'Policy version 7 loaded (active version: 7)' first\n", ""),
        ("", "Error: wanted 'Policy version 7 loaded (active version: 7)' first\n"),
        ("loaded (active version: 7)\n", "Policy version 7 \n"),
    ],
)
def test_push_accepts_only_a_whole_loaded_line(tmp_path, monkeypatch, stdout, stderr):
    monkeypatch.setattr(tb, "ACTIVE_WAIT", 0)
    gw = FakeGateway(stdout, active=(6,))
    gw.run = lambda *a, **kw: subprocess.CompletedProcess(a, 0, stdout, stderr)
    with pytest.raises(subprocess.CalledProcessError):
        tb.GatewayPolicies(gw).push("sb-0", tmp_path / "p.yaml")


def test_a_rule_without_endpoints_counts_as_still_granted():
    policy = sb.SandboxPolicy(version=2)
    policy.network_policies["odd"].CopyFrom(sb.NetworkPolicyRule(name="odd"))
    assert tb.still_granted(policy, RULE) == ["odd"]


def test_a_policy_level_feature_counts_as_still_granted():
    policy = sb.SandboxPolicy(version=2)
    policy.cedar_policy.SetInParent()
    assert tb.still_granted(policy, RULE) == [tb.WHOLE_POLICY]


def test_invented_fact_names_do_not_count():
    events = [
        {"event": "takeback.committed"},
        {"event": "policy.loaded", "helper": "A"},
        {"event": "download.unknown", "helper": "A"},
        {"event": "fetch.unknown", "helper": "A"},
        {"event": "regrant.unknown", "helper": "A"},
        {"event": "card.unknown", "helper": "A"},
        {"event": "picture.purged"},
        {"event": "receipt.ready"},
    ]
    problems = tb.check_order(events, ["A"])
    assert any("unknown event 'download.unknown'" in p for p in problems)
    assert any("missing a fact" in p for p in problems)
    assert any("picture.purged" in p for p in problems)


def test_purge_cannot_be_unlocked_by_a_helper_named_like_an_event():
    attempt = [
        {"event": "takeback.committed"},
        {"event": "receipt.ready", "helper": "x"},
        {"event": "picture.purged"},
    ]
    problems = tb.order_problems(attempt, ["receipt.ready"], finished=False)
    assert any("missing a fact" in p for p in problems)
    assert any(p.startswith("picture.purged came before") for p in problems)


# --- Claude review round 2 on PR 21 ------------------------------------------------


def rebind(h, **kw):
    return tb.HelperBinding(
        kw.get("helper_id", h.helper_id),
        kw.get("sandbox", h.sandbox),
        kw.get("replacement_policy", h.replacement_policy),
    )


@pytest.mark.parametrize("change", ["sandbox", "policy", "rule", "origin"])
def test_a_receipt_only_finishes_a_retry_with_the_same_inputs(tmp_path, ledger, change):
    hs = helpers(tmp_path, 1)
    policies = FakePolicies(["sb-0", "sb-new"])
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    assert run.run(ASSET, ORIGIN, RULE, hs).status == "complete"
    rule, origin, now = RULE, ORIGIN, hs
    if change == "sandbox":
        # A helper moved to another sandbox: the old one may still hold the grant.
        with pytest.raises(ValueError, match="helper-0 in sb-0"):
            run.run(ASSET, origin, rule, [rebind(hs[0], sandbox="sb-new")])
        return
    if change == "policy":
        other = tmp_path / "changed.yaml"
        other.write_text("version: 1\n# changed\n")
        now = [rebind(hs[0], replacement_policy=other)]
    elif change == "rule":
        rule = dict(RULE, path="/p/drawing-2")
    else:
        origin = "drawing-1-copy"
    again = run.run(ASSET, origin, rule, now)
    assert again.changed and again.status == "complete"
    assert len(policies.pushes) == 2


def test_a_newer_contradicting_attempt_outranks_an_older_complete_receipt(tmp_path, ledger):
    hs = helpers(tmp_path)
    policies = FakePolicies([h.sandbox for h in hs])
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    assert run.run(ASSET, ORIGIN, RULE, hs[:1]).status == "complete"
    policies.keep.add(hs[0].sandbox)  # the grant came back on helper-0
    assert run.run(ASSET, ORIGIN, RULE, hs).status == "incomplete"
    with pytest.raises(ValueError, match="helper-1 in sb-1"):
        run.run(ASSET, ORIGIN, RULE, hs[:1])
    again = run.run(ASSET, ORIGIN, RULE, hs)
    assert again.changed and again.status == "incomplete"


def test_a_grant_back_after_a_complete_receipt_runs_the_steps_again(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    policies = FakePolicies([h.sandbox for h in hs])
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    assert run.run(ASSET, ORIGIN, RULE, hs).status == "complete"
    policies.policy["sb-0"].network_policies["picture"].CopyFrom(picture_rule())
    policies.keep.add("sb-0")
    again = run.run(ASSET, ORIGIN, RULE, hs)
    assert again.changed and again.status == "incomplete"
    (start,) = [e for e in again.events if e["event"] == "takeback.resumed"]
    assert start["reason"] == "helper-0: live policy still grants the picture"
    assert log.count(("origin.purge", ORIGIN)) == 1


def test_a_purge_in_an_earlier_attempt_never_blocks_a_larger_helper_set(tmp_path, ledger):
    hs = helpers(tmp_path)
    run, log, _ = make(tmp_path, ledger, hs)
    assert run.run(ASSET, ORIGIN, RULE, hs[:1]).status == "complete"
    again = run.run(ASSET, ORIGIN, RULE, hs)
    assert again.changed and again.status == "complete"
    assert log.count(("origin.purge", ORIGIN)) == 2


def test_a_torn_last_line_never_swallows_the_next_attempt(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    policies = FakePolicies([h.sandbox for h in hs])
    policies.fail_push = RuntimeError("gateway went away")
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    with pytest.raises(RuntimeError):
        run.run(ASSET, ORIGIN, RULE, hs)
    with (tmp_path / "takeback/events.jsonl").open("a") as f:
        f.write('{"event":"takeback.comm')  # a crash mid-write, no newline
    policies.fail_push = None
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "complete"
    assert tb.check_order(saved(tmp_path), ["helper-0"]) == []


def test_a_deeply_nested_line_never_blocks_a_retry(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    policies = FakePolicies([h.sandbox for h in hs])
    policies.fail_push = RuntimeError("gateway went away")
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    with pytest.raises(RuntimeError):
        run.run(ASSET, ORIGIN, RULE, hs)
    with (tmp_path / "takeback/events.jsonl").open("a") as f:
        f.write("[" * 200_000 + "\n")
    policies.fail_push = None
    assert run.run(ASSET, ORIGIN, RULE, hs).status == "complete"


@pytest.mark.parametrize(
    "fields,reason",
    [
        ({"configuration_error": "bad"}, "configuration error"),
        ({"requested": ""}, "no workspace"),
        ({"configuration_admitted": False}, "configuration not admitted"),
        ({"workspace": "other"}, "another workspace"),
        ({"no_policy": True}, "no policy"),
        ({"policy_source": sb.POLICY_SOURCE_GLOBAL}, "not the sandbox's own policy"),
        ({"global_policy_version": 3}, "not the sandbox's own policy"),
        ({"policy_source": sb.POLICY_SOURCE_UNSPECIFIED}, "not the sandbox's own policy"),
    ],
)
def test_readback_refuses_what_the_gateway_did_not_admit(fields, reason):
    base = dict(configuration_admitted=True, policy_source=sb.POLICY_SOURCE_SANDBOX, workspace="w1")
    no_policy = fields.pop("no_policy", False)
    requested = fields.pop("requested", "w1")
    config = sb.GetSandboxConfigResponse(**{**base, **fields})
    if not no_policy:
        config.policy.SetInParent()
    assert tb.readback_problem(config, requested) == reason
    good = sb.GetSandboxConfigResponse(**base)
    good.policy.SetInParent()
    assert tb.readback_problem(good, "w1") is None


def test_an_unusable_readback_keeps_the_take_back_incomplete(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    policies = FakePolicies([h.sandbox for h in hs])
    policies.problem[hs[0].sandbox] = "configuration not admitted"
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "incomplete"
    assert "policy.readback_unusable" in names(report)
    assert ("origin.purge", ORIGIN) not in log


def test_an_empty_helper_list_is_refused(tmp_path, ledger):
    run, log, _ = make(tmp_path, ledger, [])
    with pytest.raises(ValueError, match="every helper"):
        run.run(ASSET, ORIGIN, RULE, [])
    assert log == []


def test_evidence_that_cannot_be_stored_is_summarised(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    loop = {}
    loop["self"] = loop

    class Odd(FakeFacts):
        def cut(self, helper):
            return tb.Observation("cut", loop)

        def rebuild(self, helper):
            return tb.Observation("rebuilt", {"blob": "x" * (tb.EVIDENCE_LIMIT + 1)})

    run, log, _ = make(tmp_path, ledger, hs, facts=Odd([]))
    report = run.run(ASSET, ORIGIN, RULE, hs)
    # Evidence that cannot be stored backs nothing; a large one keeps its hash, so it does.
    assert report.status == "incomplete"
    by_name = {e["event"]: e for e in report.events}
    assert by_name["download.cut"]["evidence"] == {"unserializable": "dict"}
    assert by_name["download.cut"]["unsupported"] is True
    assert set(by_name["card.rebuilt"]["evidence"]) == {"too_large", "sha256"}
    assert "unsupported" not in by_name["card.rebuilt"]


def test_a_held_lock_times_out_instead_of_hanging(tmp_path, ledger):
    import fcntl

    hs = helpers(tmp_path, 1)
    run, log, _ = make(tmp_path, ledger, hs)
    run.lock_timeout = 0.2
    (tmp_path / "takeback").mkdir()
    with (tmp_path / "takeback/.lock").open("a") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        with pytest.raises(TimeoutError):
            run.run(ASSET, ORIGIN, RULE, hs)
    assert log == []


def test_a_later_attempt_that_crashed_outranks_an_older_complete_receipt(tmp_path, ledger):
    hs = helpers(tmp_path)
    policies = FakePolicies([h.sandbox for h in hs])
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    assert run.run(ASSET, ORIGIN, RULE, hs[:1]).status == "complete"
    policies.keep.add(hs[0].sandbox)  # the grant came back on helper-0
    real_push = policies.push

    def push(sandbox, path):
        if sandbox == hs[1].sandbox:
            raise RuntimeError("gateway went away")
        return real_push(sandbox, path)

    policies.push = push
    with pytest.raises(RuntimeError):
        run.run(ASSET, ORIGIN, RULE, hs)  # helper-0 still grants, then a crash, no receipt
    policies.push = real_push
    with pytest.raises(ValueError, match="helper-1 in sb-1"):
        run.run(ASSET, ORIGIN, RULE, hs[:1])
    again = run.run(ASSET, ORIGIN, RULE, hs)
    assert again.changed and again.status == "incomplete"


def test_a_torn_start_row_never_hides_the_next_attempt_from_a_later_retry(tmp_path, ledger):
    hs = helpers(tmp_path)
    policies = FakePolicies([h.sandbox for h in hs])
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    assert run.run(ASSET, ORIGIN, RULE, hs[:1]).status == "complete"
    with (tmp_path / "takeback/events.jsonl").open("a") as f:
        f.write('{"event":"takeback.resu')  # a crash while writing an attempt's start row
    policies.keep.add(hs[0].sandbox)  # the grant came back on helper-0
    real_push = policies.push

    def push(sandbox, path):
        if sandbox == hs[1].sandbox:
            raise RuntimeError("gateway went away")
        return real_push(sandbox, path)

    policies.push = push
    with pytest.raises(RuntimeError):
        run.run(ASSET, ORIGIN, RULE, hs)  # its start row must survive the torn line
    policies.push = real_push
    fresh, _, _ = make(tmp_path, ledger, hs, policies=policies)  # a new process reads the file
    with pytest.raises(ValueError, match="helper-1 in sb-1"):  # its start row survived
        fresh.run(ASSET, ORIGIN, RULE, hs[:1])
    again = fresh.run(ASSET, ORIGIN, RULE, hs)
    assert again.changed and again.status == "incomplete"


def test_every_helper_gets_its_policy_at_the_same_time(tmp_path, ledger):
    # A sandbox asks for a new policy only now and then. Helpers that wait in turn
    # let the last one download for that whole time.
    hs = helpers(tmp_path, 3)
    policies = FakePolicies([h.sandbox for h in hs])
    real_push, together = policies.push, threading.Barrier(3)

    def push(sandbox, path):
        together.wait(timeout=5)  # breaks unless all three pushes run at once
        return real_push(sandbox, path)

    policies.push = push
    run, _, _ = make(tmp_path, ledger, hs, policies=policies)
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "complete"
    assert [e["helper"] for e in report.events if e["event"] == "policy.loaded"] == [
        h.helper_id for h in hs
    ]


def test_the_saved_load_names_the_policy_that_was_sent(tmp_path, ledger):
    # An outside reader compares this with the hash that OpenShell logs when it loads a
    # policy. Two audits of a passed run could not, because only the version was saved.
    hs = helpers(tmp_path, 2)
    policies = FakePolicies([h.sandbox for h in hs])
    real_push, sent = policies.push, {hs[0].sandbox: (2, "41b3ac09213d")}

    def push(sandbox, path):
        version = real_push(sandbox, path)
        policies.submitted.pop(sandbox)
        if sandbox in sent:
            policies.submitted[sandbox] = sent[sandbox]
        return version

    policies.push = push
    run, _, _ = make(tmp_path, ledger, hs, policies=policies)
    run.run(ASSET, ORIGIN, RULE, hs)
    saved = [json.loads(line) for line in (run.evidence / "events.jsonl").read_text().splitlines()]
    first, second = [e for e in saved if e["event"] == "policy.loaded"]
    assert first["version"] == 2 and first["submitted"] == [2, "41b3ac09213d"]
    assert second["version"] == 2 and "submitted" not in second  # never a guess


def test_one_failed_push_does_not_spare_the_other_helpers(tmp_path, ledger):
    hs = helpers(tmp_path, 3)
    policies = FakePolicies([h.sandbox for h in hs])
    real_push = policies.push

    def push(sandbox, path):
        if sandbox == hs[0].sandbox:
            raise RuntimeError("gateway went away")
        return real_push(sandbox, path)

    policies.push = push
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    with pytest.raises(RuntimeError):
        run.run(ASSET, ORIGIN, RULE, hs)
    assert {sandbox for sandbox, _ in policies.pushes} == {h.sandbox for h in hs[1:]}
    # The next try finds those two downloads closed. It needs the proof of who closed them.
    cuts = [e["helper"] for e in saved(tmp_path) if e["event"] == "download.cut"]
    assert cuts == [h.helper_id for h in hs[1:]]
    assert saved(tmp_path)[-1]["event"] == "takeback.interrupted"
    assert ("origin.purge", ORIGIN) not in log
    policies.push = real_push
    assert run.run(ASSET, ORIGIN, RULE, hs).status == "complete"


def test_one_failed_readback_keeps_the_proof_of_every_cut(tmp_path, ledger):
    hs = helpers(tmp_path, 3)
    policies = FakePolicies([h.sandbox for h in hs])
    real_effective = policies.effective

    def effective(sandbox, **kw):
        if sandbox == hs[0].sandbox:
            raise RuntimeError("gateway went away")
        return real_effective(sandbox, **kw)

    policies.effective = effective
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    with pytest.raises(RuntimeError, match="gateway went away"):
        run.run(ASSET, ORIGIN, RULE, hs)
    cuts = [e["helper"] for e in saved(tmp_path) if e["event"] == "download.cut"]
    assert cuts == [h.helper_id for h in hs]
    assert saved(tmp_path)[-1]["event"] == "takeback.interrupted"
    assert ("origin.purge", ORIGIN) not in log
    policies.effective = real_effective
    assert run.run(ASSET, ORIGIN, RULE, hs).status == "complete"


# --- Codex review round 3 on PR 21 -------------------------------------------------


def test_a_retry_with_another_rule_still_checks_the_first(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    policies = FakePolicies([h.sandbox for h in hs], keep_rule_after_push=[hs[0].sandbox])
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    assert run.run(ASSET, ORIGIN, RULE, hs).status == "incomplete"
    again = run.run(ASSET, ORIGIN, dict(RULE, path="/p/drawing-2"), hs)
    assert again.status == "incomplete"  # the readback still grants /p/drawing-1
    assert ("origin.purge", ORIGIN) not in log


def test_an_unreadable_line_after_a_complete_receipt_runs_the_steps_again(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    policies = FakePolicies([h.sandbox for h in hs])
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    assert run.run(ASSET, ORIGIN, RULE, hs).status == "complete"
    with (tmp_path / "takeback/events.jsonl").open("a") as f:
        f.write('{"event":"takeback.resumed",\n')  # a start row nobody can read
    again = run.run(ASSET, ORIGIN, RULE, hs)
    assert again.changed and again.status == "complete"
    assert len(policies.pushes) == 2


@pytest.mark.parametrize("after", ["policy.still_grants", "origin.closed_to_new_requests"])
def test_any_event_after_a_complete_receipt_runs_the_steps_again(tmp_path, ledger, after):
    hs = helpers(tmp_path, 1)
    policies = FakePolicies([h.sandbox for h in hs])
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    done = run.run(ASSET, ORIGIN, RULE, hs)
    row = {"event": after, "workshop": "w-test", "asset": ASSET, "revision": done.revision}
    with (tmp_path / "takeback/events.jsonl").open("a") as f:
        f.write(json.dumps(dict(row, helper="helper-0")) + "\n")
    again = run.run(ASSET, ORIGIN, RULE, hs)
    assert again.changed and len(policies.pushes) == 2


def test_the_run_uses_the_helpers_and_policy_bytes_it_started_with(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    original = hs[0].replacement_policy.read_bytes()
    policies = FakePolicies(["sb-0", "sb-1"])

    class Meddling(FakeFacts):
        def rebuild(self, helper):
            hs[0] = rebind(hs[0], sandbox="sb-1")  # the caller's list changes mid-run
            Path(helper.replacement_policy).write_text("version: 2\n")  # and our copy
            hs[0].replacement_policy.write_text("version: 3\n")  # and the caller's file
            return super().rebuild(helper)

    run, log, _ = make(tmp_path, ledger, hs, policies=policies, facts=Meddling([]))
    report = run.run(ASSET, ORIGIN, RULE, hs)
    (receipt,) = [e for e in report.events if e["event"] == "receipt.ready"]
    assert receipt["helpers"] == {"helper-0": tb._digest(b"helper-0", b"sb-0", original)}
    assert [sandbox for sandbox, _ in policies.pushes] == ["sb-0"]
    with pytest.raises(ValueError, match="helper-0 in sb-0"):
        run.run(ASSET, ORIGIN, RULE, hs)  # the changed list drops sb-0


def test_a_replaced_gateway_is_read_live_before_any_repeat(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    run, log, _ = make(tmp_path, ledger, hs)
    assert run.run(ASSET, ORIGIN, RULE, hs).status == "complete"
    run.policies = FakePolicies(["sb-0"])  # a new gateway; its sb-0 still has the picture
    again = run.run(ASSET, ORIGIN, RULE, hs)
    assert again.changed and again.status == "complete"
    assert run.policies.pushes == [("sb-0", "helper.base.yaml")]


def test_a_restore_during_the_run_ends_it_superseded_with_nothing_deleted(tmp_path, ledger):
    hs = helpers(tmp_path, 1)

    class Restoring(FakeFacts):
        def rebuild(self, helper):
            (row,) = ledger.list_withdrawn()
            ledger.restore(ASSET, row["withdrawal_revision"])
            return super().rebuild(helper)

    run, log, _ = make(tmp_path, ledger, hs, facts=Restoring([]))
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "superseded"
    assert ("origin.purge", ORIGIN) not in log
    assert "takeback.superseded" in names(report)


def test_facts_before_a_later_load_do_not_unlock_a_deletion():
    facts = ["download.cut", "fetch.denied", "regrant.refused", "card.rebuilt"]
    attempt = [
        {"event": "takeback.committed"},
        {"event": "policy.loaded", "helper": "a"},
        {"event": "policy.clean", "helper": "a"},
        *({"event": f, "helper": "a"} for f in facts),
        {"event": "policy.loaded", "helper": "a"},
        {"event": "policy.clean", "helper": "a"},
        {"event": "picture.purged"},
    ]
    problems = tb.order_problems(attempt, ["a"], finished=False)
    assert "picture.purged came before every helper's three facts" in problems


def test_a_confirming_fact_without_evidence_does_not_count(tmp_path, ledger):
    hs = helpers(tmp_path, 1)

    class Bare(FakeFacts):
        def cut(self, helper):
            return tb.Observation("cut", {})

        def denial(self, helper):
            return tb.Observation("denied", {}), tb.Observation("refused", {})

        def rebuild(self, helper):
            return tb.Observation("rebuilt", {})

    run, log, _ = make(tmp_path, ledger, hs, facts=Bare([]))
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "incomplete"
    (receipt,) = [e for e in report.events if e["event"] == "receipt.ready"]
    assert receipt["facts"] == [
        "download.cut (no evidence)",
        "fetch.denied (no evidence)",
        "regrant.refused (no evidence)",
        "card.rebuilt (no evidence)",
    ]


def test_a_gateway_older_than_the_last_push_is_not_taken_on_trust(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    run, log, _ = make(tmp_path, ledger, hs)
    assert run.run(ASSET, ORIGIN, RULE, hs).status == "complete"
    fresh = FakePolicies(["sb-0"])
    fresh.policy["sb-0"] = sb.SandboxPolicy(version=1)  # no grant, but older than our push
    run.policies = fresh
    again = run.run(ASSET, ORIGIN, RULE, hs)
    assert again.changed
    (start,) = [e for e in again.events if e["event"] == "takeback.resumed"]
    assert start["reason"] == "helper-0: live policy older than the newest verified version"


def test_the_pushed_bytes_are_the_ones_fixed_at_the_start(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    original = hs[0].replacement_policy.read_bytes()
    pushed = []

    class Recording(FakePolicies):
        def push(self, sandbox, policy_path):
            pushed.append(Path(policy_path).read_bytes())
            return super().push(sandbox, policy_path)

    class Changing:
        """The ledger, plus a caller who edits the policy file right after the snapshot."""

        def __getattr__(self, name):
            return getattr(ledger, name)

        def list_withdrawn(self):
            hs[0].replacement_policy.write_text("version: 9\n")
            return ledger.list_withdrawn()

    run, log, _ = make(tmp_path, Changing(), hs, policies=Recording(["sb-0"]))
    run.run(ASSET, ORIGIN, RULE, hs)
    assert pushed == [original]


def test_a_restore_right_after_the_purge_is_reported_superseded(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    run, log, _ = make(tmp_path, ledger, hs)
    hold = ledger.holding_writes

    @contextmanager
    def restore_after_purge():
        with hold():
            yield
        assert ("origin.purge", ORIGIN) in log
        (kept,) = ledger.list_withdrawn()
        ledger.restore(ASSET, kept["withdrawal_revision"])

    ledger.holding_writes = restore_after_purge
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "superseded"


# --- breaks that survived the first round-3 pass ---------------------------------------


def test_another_workshops_clean_receipt_never_answers_for_this_one(tmp_path, ledger):
    folder = tmp_path / "shared"
    hs = helpers(tmp_path, 1)
    policies = FakePolicies([h.sandbox for h in hs])
    first, _, _ = make(tmp_path, ledger, hs, evidence=folder, workshop="w-a", policies=policies)
    assert first.run(ASSET, ORIGIN, RULE, hs).status == "complete"
    second, _, _ = make(tmp_path, ledger, hs, evidence=folder, workshop="w-b", policies=policies)
    again = second.run(ASSET, ORIGIN, RULE, hs)  # the live policy is clean already
    assert again.changed and again.status == "complete"  # but w-b gathers its own facts


def test_a_deletion_before_every_clean_readback_fails_the_order():
    facts = ["download.cut", "fetch.denied", "regrant.refused", "card.rebuilt"]
    attempt = [
        {"event": "takeback.committed"},
        {"event": "policy.loaded", "helper": "a"},
        {"event": "policy.still_grants", "helper": "a"},
        *({"event": f, "helper": "a"} for f in facts),
        {"event": "quarantine.settled", "helper": "a"},
        {"event": "picture.purging"},
        {"event": "picture.purged"},
    ]
    problems = tb.order_problems(attempt, ["a"], finished=False)
    assert problems == ["picture.purged came before every helper's clean readback"]


def test_the_purge_step_checks_the_order_as_if_it_had_happened(tmp_path, ledger):
    # Defense in depth: run() only purges after every fact, so call the step directly.
    hs = helpers(tmp_path, 1)
    run, log, _ = make(tmp_path, ledger, hs)
    run.events = [{"event": "takeback.committed"}, {"event": "policy.loaded", "helper": "helper-0"}]
    run.attempt_start = 0
    bound = run._snapshot(hs)
    with pytest.raises(tb.OrderError, match="three facts"):
        run._purge(ORIGIN, bound, [RULE])
    assert ("origin.purge", ORIGIN) not in log


def test_a_repeat_with_an_unusable_live_readback_runs_again(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    policies = FakePolicies([h.sandbox for h in hs])
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    assert run.run(ASSET, ORIGIN, RULE, hs).status == "complete"
    policies.problem["sb-0"] = "configuration not admitted"
    again = run.run(ASSET, ORIGIN, RULE, hs)
    assert again.changed
    (start,) = [e for e in again.events if e["event"] == "takeback.resumed"]
    assert start["reason"] == "helper-0: configuration not admitted"


def test_an_incomplete_receipt_with_a_clean_policy_runs_again(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    policies = FakePolicies([h.sandbox for h in hs])
    run, log, _ = make(tmp_path, ledger, hs, policies=policies, facts=FakeFacts([], cut=False))
    assert run.run(ASSET, ORIGIN, RULE, hs).status == "incomplete"
    run.facts = FakeFacts([])
    again = run.run(ASSET, ORIGIN, RULE, hs)
    assert again.changed and again.status == "complete"


def test_a_receipt_with_no_start_before_it_never_finishes_a_retry(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    policies = FakePolicies([h.sandbox for h in hs])
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    assert run.run(ASSET, ORIGIN, RULE, hs).status == "complete"
    record = tmp_path / "takeback/events.jsonl"
    receipt = [x for x in record.read_text().splitlines() if '"receipt.ready"' in x]
    record.write_text("\n".join(receipt) + "\n")  # the receipt alone
    again = run.run(ASSET, ORIGIN, RULE, hs)
    assert again.changed and again.status == "complete"


def test_a_repeat_checks_every_withdrawn_rule_live(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    policies = FakePolicies([h.sandbox for h in hs])
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    second = dict(RULE, path="/p/drawing-2")
    assert run.run(ASSET, ORIGIN, RULE, hs).status == "complete"
    assert run.run(ASSET, ORIGIN, second, hs).status == "complete"  # the ledger holds both
    policies.policy["sb-0"].network_policies["picture"].CopyFrom(picture_rule())  # drawing-1
    again = run.run(ASSET, ORIGIN, second, hs)
    assert again.changed
    (start,) = [e for e in again.events if e["event"] == "takeback.resumed"][-1:]
    assert start["reason"] == "helper-0: live policy still grants the picture"


# --- Claude review round 4 on PR 21 -------------------------------------------------


def test_a_one_shot_iterable_of_helpers_is_read_once(tmp_path, ledger):
    hs = helpers(tmp_path)
    run, log, policies = make(tmp_path, ledger, hs)
    report = run.run(ASSET, ORIGIN, RULE, (h for h in hs))
    assert report.status == "complete"
    (receipt,) = [e for e in report.events if e["event"] == "receipt.ready"]
    assert sorted(receipt["helpers"]) == ["helper-0", "helper-1"]
    assert len(policies.pushes) == 2


def test_duplicate_helper_in_distinct_sandboxes_is_refused(tmp_path, ledger):
    first, second = helpers(tmp_path)
    hs = [first, rebind(second, helper_id=first.helper_id)]
    run, log, _ = make(tmp_path, ledger, hs)
    before = ledger.revision
    with pytest.raises(ValueError, match="each helper once"):
        run.run(ASSET, ORIGIN, RULE, hs)
    assert ledger.revision == before and log == []


def test_two_helpers_in_one_sandbox_are_refused(tmp_path, ledger):
    hs = helpers(tmp_path)
    same = [hs[0], rebind(hs[1], sandbox=hs[0].sandbox)]
    run, log, _ = make(tmp_path, ledger, same)
    with pytest.raises(ValueError, match="own sandbox"):
        run.run(ASSET, ORIGIN, RULE, same)
    assert log == []


def test_a_hidden_start_row_still_holds_its_helpers(tmp_path, ledger):
    hs = helpers(tmp_path)
    policies = FakePolicies([h.sandbox for h in hs], keep_rule_after_push=[hs[1].sandbox])
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    assert run.run(ASSET, ORIGIN, RULE, hs).status == "incomplete"
    record = tmp_path / "takeback/events.jsonl"
    lines = record.read_text().splitlines()
    record.write_text(
        "\n".join("{torn" if '"takeback.committed"' in x else x for x in lines) + "\n"
    )
    with pytest.raises(ValueError, match="helper-1 in sb-1"):
        run.run(ASSET, ORIGIN, RULE, hs[:1])
    assert ("origin.purge", ORIGIN) not in log


def test_an_unreadable_bindings_record_stops_the_run(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    policies = FakePolicies([h.sandbox for h in hs], keep_rule_after_push=[hs[0].sandbox])
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    run.run(ASSET, ORIGIN, RULE, hs)
    (kept,) = (tmp_path / "takeback/bindings").iterdir()
    kept.write_text("{")
    with pytest.raises(ValueError, match="cannot be read"):
        run.run(ASSET, ORIGIN, RULE, hs)


def test_a_restore_cannot_land_while_the_bytes_are_deleted(tmp_path, ledger):
    import sqlite3

    hs = helpers(tmp_path, 1)
    run, log, _ = make(tmp_path, ledger, hs)
    seen = []
    real = run.picture.purge

    def purge(origin_id, *, timeout):
        with closing(Ledger(tmp_path / "work.sqlite")) as other:
            other.db.execute("PRAGMA busy_timeout=100")
            (kept,) = other.list_withdrawn()
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                other.restore(ASSET, kept["withdrawal_revision"])
            seen.append("refused")
        real(origin_id, timeout=timeout)

    run.picture.purge = purge
    assert run.run(ASSET, ORIGIN, RULE, hs).status == "complete"
    assert seen == ["refused"]


def test_a_rule_added_during_the_run_holds_the_deletion(tmp_path, ledger):
    hs = helpers(tmp_path, 1)

    class Adding(FakeFacts):
        def rebuild(self, helper):
            ledger.take_back(ASSET, rule=dict(RULE, path="/p/drawing-2"))
            return super().rebuild(helper)

    run, log, _ = make(tmp_path, ledger, hs, facts=Adding([]))
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "incomplete"
    assert "takeback.rules_changed" in names(report)
    assert ("origin.purge", ORIGIN) not in log


def test_a_revision_that_only_looks_fresh_still_reads_the_record(tmp_path, ledger):
    hs = helpers(tmp_path)
    policies = FakePolicies([h.sandbox for h in hs], keep_rule_after_push=[hs[1].sandbox])
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    assert run.run(ASSET, ORIGIN, RULE, hs).status == "incomplete"

    class Racing:
        """Another caller's take-back landed between our revision read and our own call."""

        revision = 0

        def __getattr__(self, name):
            return getattr(ledger, name)

    late, _, _ = make(tmp_path, Racing(), hs, policies=policies)
    with pytest.raises(ValueError, match="helper-1 in sb-1"):
        late.run(ASSET, ORIGIN, RULE, hs[:1])


def test_the_row_after_a_torn_fragment_stays_readable(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    policies = FakePolicies([h.sandbox for h in hs])
    policies.fail_push = RuntimeError("gateway went away")
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    with pytest.raises(RuntimeError):
        run.run(ASSET, ORIGIN, RULE, hs)
    with (tmp_path / "takeback/events.jsonl").open("a") as f:
        f.write('{"event":"takeback.comm')  # a crash mid-write, no newline
    policies.fail_push = None
    run.run(ASSET, ORIGIN, RULE, hs)
    assert [e["event"] for e in saved(tmp_path)].count("takeback.resumed") == 1


def test_a_fresh_looking_revision_keeps_the_earlier_attempts_in_the_report(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    policies = FakePolicies([h.sandbox for h in hs], keep_rule_after_push=[hs[0].sandbox])
    run, log, _ = make(tmp_path, ledger, hs, policies=policies)
    first = run.run(ASSET, ORIGIN, RULE, hs)

    class Racing:
        revision = 0

        def __getattr__(self, name):
            return getattr(ledger, name)

    late, _, _ = make(tmp_path, Racing(), hs, policies=policies)
    again = late.run(ASSET, ORIGIN, RULE, hs)
    assert again.events[: len(first.events)] == first.events


# --- LP14b: the quarantine between the facts and the deletion ------------------------


def test_the_quarantine_runs_after_the_facts_and_before_the_purge(tmp_path, ledger):
    hs = helpers(tmp_path)
    run, log, _ = make(tmp_path, ledger, hs)
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "complete"
    ev = names(report)
    settled = [i for i, e in enumerate(ev) if e == "quarantine.settled"]
    assert len(settled) == 2
    assert min(settled) > max(i for i, e in enumerate(ev) if e == "card.rebuilt")
    assert max(settled) < ev.index("picture.purged")
    assert tb.check_order(report.events, ["helper-0", "helper-1"]) == []


def test_a_helper_that_cannot_settle_holds_the_deletion(tmp_path, ledger):
    hs = helpers(tmp_path)
    run, log, _ = make(tmp_path, ledger, hs, quarantine=FakeQuarantine(stuck=["sb-1"]))
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "incomplete"
    assert ("origin.purge", ORIGIN) not in log
    assert "quarantine.could_not_settle" in names(report)


def test_no_quarantine_runs_for_an_unclean_helper(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    policies = FakePolicies([h.sandbox for h in hs], keep_rule_after_push=[hs[0].sandbox])
    quarantine = FakeQuarantine()
    run, log, _ = make(tmp_path, ledger, hs, policies=policies, quarantine=quarantine)
    assert run.run(ASSET, ORIGIN, RULE, hs).status == "incomplete"
    assert quarantine.calls == []


def test_a_deletion_before_the_quarantine_settles_fails_the_order():
    facts = ["download.cut", "fetch.denied", "regrant.refused", "card.rebuilt"]
    attempt = [
        {"event": "takeback.committed"},
        {"event": "policy.loaded", "helper": "a"},
        {"event": "policy.clean", "helper": "a"},
        *({"event": f, "helper": "a"} for f in facts),
        {"event": "quarantine.settled", "helper": "a"},
        {"event": "quarantine.late_grant_found", "helper": "a"},
        {"event": "picture.purging"},
        {"event": "picture.purged"},
    ]
    problems = tb.order_problems(attempt, ["a"], finished=False)
    assert problems == ["picture.purged came before every helper's quarantine settled"]


def test_the_quarantine_can_only_write_quarantine_events(tmp_path, ledger):
    hs = helpers(tmp_path, 1)

    class Forging(FakeQuarantine):
        def settle(self, sandbox, policy_path, rules, record, floor=0):
            record("picture.purged")
            return "settled"

    run, log, _ = make(tmp_path, ledger, hs, quarantine=Forging())
    with pytest.raises(ValueError, match="unknown quarantine event"):
        run.run(ASSET, ORIGIN, RULE, hs)
    assert ("origin.purge", ORIGIN) not in log


def test_the_quarantine_gets_this_withdrawal_and_every_rule(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    seen = []

    class Watching(FakeQuarantine):
        def settle(self, sandbox, policy_path, rules, record, floor=0):
            seen.append((sandbox, Path(policy_path).read_text(), rules))
            return super().settle(sandbox, policy_path, rules, record, floor)

    run, log, _ = make(tmp_path, ledger, hs, quarantine=Watching())
    report = run.run(ASSET, ORIGIN, RULE, hs)
    ((sandbox, text, rules),) = seen
    assert report.status == "complete"
    assert (sandbox, text) == ("sb-0", "version: 1\n")
    assert [(r["host"], r["path"]) for r in rules] == [(HOST, PATH)]


def test_a_new_load_after_settling_needs_a_new_settle():
    facts = ["download.cut", "fetch.denied", "regrant.refused", "card.rebuilt"]
    attempt = [
        {"event": "takeback.committed"},
        {"event": "policy.loaded", "helper": "a"},
        {"event": "policy.clean", "helper": "a"},
        *({"event": f, "helper": "a"} for f in facts),
        {"event": "quarantine.settled", "helper": "a"},
        {"event": "policy.loaded", "helper": "a"},
        {"event": "policy.clean", "helper": "a"},
        *({"event": f, "helper": "a"} for f in facts),
        {"event": "picture.purging"},
        {"event": "picture.purged"},
    ]
    problems = tb.order_problems(attempt, ["a"], finished=False)
    assert problems == ["picture.purged came before every helper's quarantine settled"]


def test_a_settle_before_any_load_does_not_count():
    attempt = [
        {"event": "takeback.committed"},
        {"event": "quarantine.settled", "helper": "a"},
        {"event": "picture.purged"},
    ]
    problems = tb.order_problems(attempt, ["a"], finished=False)
    assert "picture.purged came before every helper's quarantine settled" in problems


def test_a_helper_that_changes_after_settling_holds_the_purge(tmp_path, ledger):
    hs = helpers(tmp_path)
    quarantine = FakeQuarantine(late={"sb-1": "the grant came back"})
    run, log, _ = make(tmp_path, ledger, hs, quarantine=quarantine)
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "incomplete"
    assert ("origin.purge", ORIGIN) not in log
    assert "picture.purged" not in names(report)
    (row,) = [e for e in report.events if e["event"] == "quarantine.could_not_settle"]
    assert (row["helper"], row["reason"]) == ("helper-1", "before the purge: the grant came back")


def test_the_final_check_runs_for_every_helper_inside_the_writer_slot(tmp_path, ledger):
    hs = helpers(tmp_path)
    seen = []

    class Watching(FakeQuarantine):
        def final_check(self, sandbox, rules, floor=0, *, timeout):
            import sqlite3

            # A second connection cannot write while the slot is held.
            with closing(Ledger(tmp_path / "work.sqlite")) as other:
                other.db.execute("PRAGMA busy_timeout=100")
                try:
                    other.db.execute("BEGIN IMMEDIATE")
                    seen.append((sandbox, "free"))
                    other.db.rollback()
                except sqlite3.OperationalError:
                    seen.append((sandbox, "held"))
            return super().final_check(sandbox, rules, floor, timeout=timeout)

    run, log, _ = make(tmp_path, ledger, hs, quarantine=Watching())
    assert run.run(ASSET, ORIGIN, RULE, hs).status == "complete"
    assert seen == [("sb-0", "held"), ("sb-1", "held")]
    assert ("origin.purge", ORIGIN) in log


def test_the_quarantine_starts_from_the_verified_version(tmp_path, ledger):
    hs = helpers(tmp_path)
    quarantine = FakeQuarantine(version=99)
    run, log, policies = make(tmp_path, ledger, hs, quarantine=quarantine)
    report = run.run(ASSET, ORIGIN, RULE, hs)
    clean = {e["helper"]: e["version"] for e in report.events if e["event"] == "policy.clean"}
    assert [f for _, f in quarantine.floors] == [clean["helper-0"], clean["helper-1"]]
    assert all(f > 0 for _, f in quarantine.floors)
    # The final check starts from the version each helper settled at.
    assert [f for _, f in quarantine.final] == [99, 99]


def test_a_complete_receipt_without_a_purge_fails_the_order():
    facts = ["download.cut", "fetch.denied", "regrant.refused", "card.rebuilt"]
    events = [
        {"event": "takeback.committed"},
        {"event": "policy.loaded", "helper": "a"},
        {"event": "policy.clean", "helper": "a"},
        *({"event": f, "helper": "a"} for f in facts),
        {"event": "receipt.ready", "status": "complete"},
    ]
    assert tb.check_order(events, ["a"]) == ["a complete receipt needs picture.purged before it"]
    events[-1]["status"] = "incomplete"
    assert tb.check_order(events, ["a"]) == []


def test_a_saved_complete_receipt_with_no_purge_runs_again(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    run, log, _ = make(tmp_path, ledger, hs)
    assert run.run(ASSET, ORIGIN, RULE, hs).status == "complete"
    record = tmp_path / "takeback" / "events.jsonl"
    kept = [line for line in record.read_text().splitlines() if '"picture.purged"' not in line]
    record.write_text("".join(line + "\n" for line in kept))
    log.clear()
    again = run.run(ASSET, ORIGIN, RULE, hs)
    assert again.changed and again.status == "complete"
    assert "takeback.repeat" not in names(again)
    assert ("origin.purge", ORIGIN) in log


def with_quarantine(run, in_flight):
    now = [0.0]
    drafts = []

    class Drafts:
        def pending(self, sandbox, *, timeout):
            assert timeout > 0
            return list(drafts)

        def reject(self, sandbox, chunk_id, reason, *, timeout):
            assert timeout > 0
            drafts.remove(chunk_id)

    def sleep(seconds):
        now[0] += seconds

    run.quarantine = st.Settle(
        run.policies, Drafts(), in_flight, tb._grants, clock=lambda: now[0], sleep=sleep, deadline=6
    )
    return drafts


def test_later_revision_write_can_predate_an_added_rule(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    run, log, _ = make(tmp_path, ledger, hs)
    decisions = tmp_path / "decisions.jsonl"
    close = run.picture.takeback

    def add_rule(origin):
        close(origin)
        ledger.grant("cd" * 32)
        revision = ledger.revision
        decisions.write_text(
            json.dumps(
                dict(phase="validate", decision="allow", decision_id="ab", ledger_revision=revision)
            )
            + "\n"
        )
        ledger.take_back(ASSET, rule=dict(RULE, path="/p/drawing-2"))
        assert ledger.revision == revision and len(ledger.list_withdrawn()) == 2

    run.picture.takeback = add_rule
    with_quarantine(
        run,
        lambda timeout: st.writes_in_flight(decisions, tmp_path / "gateway.log", timeout=timeout),
    )
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "incomplete"
    assert "quarantine.write_in_flight" in names(report)
    assert ("origin.purge", ORIGIN) not in log


def test_draft_arriving_as_the_last_write_answers_blocks_purge(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    run, log, _ = make(tmp_path, ledger, hs)

    def last_response(timeout):
        if ledger.db.in_transaction:
            drafts.append("late")
        return []

    drafts = with_quarantine(run, last_response)
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert drafts == ["late"]
    assert report.status == "incomplete"
    assert ("origin.purge", ORIGIN) not in log


def test_later_startup_line_cannot_allow_a_purge(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    run, log, _ = make(tmp_path, ledger, hs)
    decisions = tmp_path / "decisions.jsonl"
    gateway_log = tmp_path / "gateway.log"
    decisions.write_text(
        json.dumps(
            dict(phase="validate", decision="allow", decision_id="ab", time="2026-12-18T16:29:49Z")
        )
        + "\n"
    )
    gateway_log.write_text(
        "2026-12-18T16:30:00Z  INFO openshell_server::cli: Starting OpenShell server\n"
    )
    with_quarantine(
        run, lambda timeout: st.writes_in_flight(decisions, gateway_log, timeout=timeout)
    )
    assert run.run(ASSET, ORIGIN, RULE, hs).status == "incomplete"
    assert ("origin.purge", ORIGIN) not in log


@pytest.mark.parametrize("budget", [5, 8])
def test_one_final_budget_for_every_read_and_purge(tmp_path, ledger, monkeypatch, budget):
    from types import SimpleNamespace

    hs = helpers(tmp_path)
    run, log, policies = make(tmp_path, ledger, hs)
    run.final_deadline = budget
    now = [0.0]
    seen = []
    monkeypatch.setattr(tb, "time", SimpleNamespace(monotonic=lambda: now[0]))

    def spend(timeout):
        if ledger.db.in_transaction:
            seen.append(timeout)
            now[0] += 1

    def in_flight(timeout=None):
        spend(timeout)
        return []

    with_quarantine(run, in_flight)

    def advance(seconds):
        now[0] += seconds

    run.quarantine.clock = lambda: now[0]
    run.quarantine.sleep = advance
    effective = policies.effective

    def read(sandbox, timeout=None):
        spend(timeout)
        return effective(sandbox)

    def pending(sandbox, timeout=None):
        spend(timeout)
        return []

    def purge(origin, timeout=None):
        spend(timeout)
        log.append(("origin.purge", origin))

    policies.effective, run.quarantine.drafts.pending, run.picture.purge = read, pending, purge
    report = run.run(ASSET, ORIGIN, RULE, hs)
    if budget == 5:
        assert report.status == "incomplete"
        assert ("origin.purge", ORIGIN) not in log
        assert any(e.get("reason") == "out of time" for e in report.events)
        assert seen == [5, 4, 3, 2, 1]
    else:
        assert report.status == "complete"
        assert seen == [8, 7, 6, 5, 4, 3, 2]


def test_origin_timeout_holds_the_purge(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    run, log, _ = make(tmp_path, ledger, hs)

    def slow(origin, timeout=None):
        if timeout is not None:
            raise TimeoutError
        log.append(("origin.purge", origin))

    run.picture.purge = slow
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "incomplete"
    assert ("origin.purge", ORIGIN) not in log
    assert any(e.get("reason") == "out of time" for e in report.events)


def test_gateway_adapters_pass_timeouts(tmp_path):
    from unittest.mock import MagicMock

    gw = MagicMock()
    gw.run.return_value.stdout = SET_OUTPUT
    policies = tb.GatewayPolicies(gw)
    policies.push("sb-0", tmp_path / "p.yaml", timeout=4)
    assert gw.run.call_args.kwargs["timeout"] == 4
    call = gw.channel.return_value.__enter__.return_value.unary_unary.return_value
    call.return_value = sb.GetSandboxConfigResponse()
    policies.effective("sb-0", timeout=3)
    assert call.call_args.kwargs["timeout"] == 3
    drafts = st.GatewayDrafts(gw)
    call.return_value = MagicMock(chunks=[])
    drafts.pending("sb-0", timeout=2)
    assert call.call_args.kwargs["timeout"] == 2
    drafts.reject("sb-0", "a", st.REJECT_REASON, timeout=1)
    assert call.call_args.kwargs["timeout"] == 1


@pytest.mark.parametrize("fresh", [True, False])
def test_late_grant_requires_fresh_facts_only_for_repushed_helper(tmp_path, ledger, fresh):
    hs = helpers(tmp_path)
    run, log, policies = make(tmp_path, ledger, hs)
    with_quarantine(run, lambda timeout: [])
    rebuild = run.facts.rebuild

    def late(helper):
        if helper.sandbox == "sb-0":
            if ("fact.rebuild", helper.helper_id) not in log:
                policy = policies.policy[helper.sandbox]
                policy.version += 1
                policy.network_policies["picture"].CopyFrom(picture_rule())
            elif not fresh:
                return tb.Observation("not_rebuilt", {"reason": "failed after repush"})
        return rebuild(helper)

    run.facts.rebuild = late
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == ("complete" if fresh else "incomplete")
    events = report.events
    after = names(report).index("quarantine.repushed") + 1
    if not fresh:
        assert ("origin.purge", ORIGIN) not in log
    purge = names(report).index("picture.purged") if fresh else len(events)
    observed = [
        (e["helper"], e["event"]) for e in events[after:purge] if e["event"] in tb.FACT_NAMES
    ]
    expected = [
        "download.cut",
        "fetch.denied",
        "regrant.refused",
        "card.rebuilt" if fresh else "card.not_rebuilt",
    ]
    assert observed == [("helper-0", name) for name in expected]
    assert events[-1]["facts"][:4] == expected
    assert len(events[-1]["facts"]) == 8
    assert tb.check_order(events, ["helper-0", "helper-1"]) == []


def test_repush_invalidates_prior_readback_and_facts():
    attempt = [
        {"event": "takeback.committed"},
        {"event": "policy.loaded", "helper": "a"},
        {"event": "policy.clean", "helper": "a"},
        *({"event": name, "helper": "a"} for name in tb.CONFIRMED),
        {"event": "quarantine.repushed", "helper": "a"},
        {"event": "quarantine.settled", "helper": "a"},
        {"event": "picture.purged"},
    ]
    problems = tb.order_problems(attempt, ["a"], finished=False)
    assert "picture.purged came before every helper's three facts" in problems
    assert "picture.purged came before every helper's clean readback" in problems


def test_rejection_record_failure_interrupts_before_purge(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    run, log, _ = make(tmp_path, ledger, hs)
    drafts = with_quarantine(run, lambda timeout: [])
    drafts.extend(["first", "second"])
    record = run._event

    def fail(name, **fields):
        if name == "quarantine.draft_rejected":
            raise OSError("cannot record rejection")
        return record(name, **fields)

    run._event = fail
    with pytest.raises(OSError, match="cannot record rejection"):
        run.run(ASSET, ORIGIN, RULE, hs)
    assert drafts == ["second"]
    assert saved(tmp_path)[-1]["event"] == "takeback.interrupted"
    assert ("origin.purge", ORIGIN) not in log


def test_repeat_rejects_clean_version_two_after_settling_at_five(tmp_path, ledger):
    hs = helpers(tmp_path)
    run, log, policies = make(tmp_path, ledger, hs)
    with_quarantine(run, lambda timeout: [])
    rebuild = run.facts.rebuild

    def newer(helper):
        if helper.sandbox == "sb-1":
            policies.policy[helper.sandbox].version = 5
        return rebuild(helper)

    run.facts.rebuild = newer
    first = run.run(ASSET, ORIGIN, RULE, hs)
    assert first.status == "complete"
    assert [e["version"] for e in first.events if e["event"] == "quarantine.settled"] == [2, 5]
    retry, _, _ = make(tmp_path, ledger, hs, policies=policies)
    assert retry.run(ASSET, ORIGIN, RULE, hs).status == "already_taken_back"
    policies.policy["sb-1"].version = 2
    again = retry.run(ASSET, ORIGIN, RULE, hs)
    assert again.changed
    start = next(e for e in again.events if e["event"] == "takeback.resumed")
    assert start["reason"] == "helper-1: live policy older than the newest verified version"


def test_repeat_keeps_the_highest_clean_version_in_this_attempt(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    run, _, policies = make(tmp_path, ledger, hs)
    policies.push("sb-0", hs[0].replacement_policy)
    bound = run._snapshot(hs)
    run.events = [
        {"event": "takeback.committed"},
        {"event": "policy.clean", "helper": "helper-0", "version": 9},
        {"event": "takeback.resumed"},
        {"event": "policy.loaded", "helper": "helper-0", "version": 2},
        {"event": "policy.clean", "helper": "helper-0", "version": 5},
        {"event": "quarantine.settled", "helper": "helper-0", "version": 4},
    ]
    policies.policy["sb-0"].version = 4
    assert run._live_clean(bound, [RULE]) is not None
    policies.policy["sb-0"].version = 5
    assert run._live_clean(bound, [RULE]) is None


def test_repeat_requires_readable_verified_versions(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    run, _, _ = make(tmp_path, ledger, hs)
    assert run.run(ASSET, ORIGIN, RULE, hs).status == "complete"
    rows = saved(tmp_path)
    for row in rows:
        if row["event"] == "quarantine.settled":
            del row["version"]
    (run.evidence / "events.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    assert run.run(ASSET, ORIGIN, RULE, hs).changed


def test_crash_after_deletion_replays_purge_from_saved_intent(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    run, _, policies = make(tmp_path, ledger, hs)
    path = tmp_path / "origin"
    path.write_bytes(b"fixture")
    before = []
    record = run._event

    def crash(name, **fields):
        if name == "picture.purged":
            raise OSError("completion write failed")
        return record(name, **fields)

    def purge(origin, *, timeout):
        before.append((path.exists(), saved(tmp_path)[-1]["event"]))
        path.unlink(missing_ok=True)

    run._event = crash
    run.picture.purge = purge
    with pytest.raises(OSError, match="completion write failed"):
        run.run(ASSET, ORIGIN, RULE, hs)
    assert not path.exists()
    assert before == [(True, "picture.purging")]
    assert saved(tmp_path)[-1]["event"] == "takeback.interrupted"
    retry, _, _ = make(tmp_path, ledger, hs, policies=policies)
    retry.picture.purge = purge
    report = retry.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "complete"
    assert before[-1] == (False, "picture.purging")
    assert names(report).count("picture.purging") == 2
    assert names(report).count("picture.purged") == 1
    assert tb.check_order(saved(tmp_path), ["helper-0"]) == []
    assert retry.run(ASSET, ORIGIN, RULE, hs).status == "already_taken_back"
    assert len(before) == 2


def test_purge_intent_and_completion_share_the_writer_slot(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    run, _, _ = make(tmp_path, ledger, hs)
    record = run._event
    seen = []

    def watch(name, **fields):
        if name in ("picture.purging", "picture.purged"):
            seen.append((name, fields["origin_id"], ledger.db.in_transaction))
        return record(name, **fields)

    run._event = watch
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert seen == [("picture.purging", ORIGIN, True), ("picture.purged", ORIGIN, True)]
    assert report.status == "complete"


def test_purge_without_prior_intent_fails_order(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    run, _, _ = make(tmp_path, ledger, hs)
    events = run.run(ASSET, ORIGIN, RULE, hs).events
    missing = [e for e in events if e["event"] != "picture.purging"]
    assert tb.check_order(missing, ["helper-0"]) == ["picture.purged needs picture.purging first"]
    missing.insert(-1, {"event": "picture.purging", "origin_id": ORIGIN})
    assert "picture.purged needs picture.purging first" in tb.check_order(missing, ["helper-0"])


def test_purge_intent_failure_stops_deletion(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    run, log, _ = make(tmp_path, ledger, hs)
    record = run._event

    def fail(name, **fields):
        if name == "picture.purging":
            raise OSError("intent failed")
        return record(name, **fields)

    run._event = fail
    with pytest.raises(OSError, match="intent failed"):
        run.run(ASSET, ORIGIN, RULE, hs)
    assert ("origin.purge", ORIGIN) not in log


def test_purge_intent_consuming_deadline_stops_deletion(tmp_path, ledger, monkeypatch):
    from types import SimpleNamespace

    hs = helpers(tmp_path, 1)
    run, log, _ = make(tmp_path, ledger, hs)
    record = run._event
    now = [0.0]
    monkeypatch.setattr(tb, "time", SimpleNamespace(monotonic=lambda: now[0]))

    def slow(name, **fields):
        if name == "picture.purging":
            now[0] += run.final_deadline
        return record(name, **fields)

    run._event = slow
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "incomplete"
    assert ("origin.purge", ORIGIN) not in log
    assert any(e.get("reason") == "out of time" for e in report.events)


def saved_evidence(tmp_path, event):
    """The evidence the run wrote to disk for each event of this name."""
    rows = (tmp_path / "takeback/events.jsonl").read_text().splitlines()
    found = [json.loads(r) for r in rows]
    return [r.get("evidence") for r in found if r["event"] == event]


class IdleFacts(FakeFacts):
    """Nothing was downloading when the picture was taken back."""

    def __init__(self, log, evidence):
        super().__init__(log)
        self.evidence = evidence

    def cut(self, helper):
        self.log.append(("fact.cut", helper.helper_id))
        return tb.Observation("none_open", self.evidence)


def test_nothing_open_to_cut_counts_when_its_evidence_is_saved(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    idle = {"before": {"requests": 1, "completed": 1}, "after": {"requests": 1, "completed": 1}}
    run, _, _ = make(tmp_path, ledger, hs, facts=IdleFacts([], idle))
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "complete"
    assert "download.none_open" in names(report)
    assert "download.cut" not in names(report)
    assert tb.check_order(report.events, [h.helper_id for h in hs]) == []
    assert saved_evidence(tmp_path, "download.none_open") == [idle]


def test_nothing_open_without_evidence_does_not_count(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    run, log, _ = make(tmp_path, ledger, hs, facts=IdleFacts([], {}))
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "incomplete"
    final = report.events[-1]
    assert "download.none_open (no evidence)" in final["facts"]
    assert "picture.purged" not in names(report)
    assert ("origin.purge", ORIGIN) not in log


def test_counters_are_read_after_the_origin_closes_and_before_the_push(tmp_path, ledger):
    hs = helpers(tmp_path, 2)
    log = []
    policies = FakePolicies([h.sandbox for h in hs])

    class Ordered(FakeFacts):
        def before_push(self, helper):
            self.log.append(("fact.before_push", helper.helper_id, len(policies.pushes)))

    run, _, _ = make(tmp_path, ledger, hs, facts=Ordered(log), policies=policies)
    run.picture.log = log  # one shared log for the origin and the facts
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "complete"
    closed = log.index(("origin.takeback", ORIGIN))
    reads = [i for i, row in enumerate(log) if row[0] == "fact.before_push"]
    assert [log[i][1] for i in reads] == [h.helper_id for h in hs]
    assert all(i > closed for i in reads)
    assert all(log[i][2] == 0 for i in reads)  # no helper had been pushed yet


class AllSentFacts(FakeFacts):
    """Every card had already gone out: nothing was left to rebuild."""

    def __init__(self, log, evidence):
        super().__init__(log)
        self.evidence = evidence

    def rebuild(self, helper):
        self.log.append(("fact.rebuild", helper.helper_id))
        return tb.Observation("none_unsent", self.evidence)


def test_no_unsent_card_counts_when_the_sent_cards_are_saved(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    run, _, _ = make(tmp_path, ledger, hs, facts=AllSentFacts([], {"already_sent": [7]}))
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "complete"
    assert "card.none_unsent" in names(report)
    assert "card.rebuilt" not in names(report)
    assert saved_evidence(tmp_path, "card.none_unsent") == [{"already_sent": [7]}]


def test_no_unsent_card_without_evidence_does_not_count(tmp_path, ledger):
    hs = helpers(tmp_path, 1)
    run, log, _ = make(tmp_path, ledger, hs, facts=AllSentFacts([], {}))
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "incomplete"
    assert "card.none_unsent (no evidence)" in report.events[-1]["facts"]
    assert "picture.purged" not in names(report)
    assert ("origin.purge", ORIGIN) not in log


def recording_pushes(policies):
    """Record the bytes each push sends, as the gateway would receive them."""
    pushed = []
    real = policies.push

    def push(sandbox, policy_path, **kw):
        pushed.append((sandbox, Path(policy_path).read_bytes()))
        return real(sandbox, policy_path, **kw)

    policies.push = push
    return pushed


@pytest.mark.parametrize("target", [0, 1])
def test_a_policy_changed_before_the_push_stops_the_run_and_a_retry_completes(
    tmp_path, ledger, target
):
    hs = helpers(tmp_path, 2)
    other = tmp_path / "helper-1.yaml"
    other.write_text("version: 1\n# helper-1\n")  # its own saved copy, not a shared one
    hs[1] = rebind(hs[1], replacement_policy=other)
    originals = [h.replacement_policy.read_bytes() for h in hs]
    policies = FakePolicies([h.sandbox for h in hs])
    pushed = recording_pushes(policies)
    seen = []

    class Meddling(FakeFacts):
        def before_push(self, helper):
            seen.append(helper)
            if helper.helper_id == "helper-1":  # the last hook edits a saved copy
                Path(seen[target].replacement_policy).write_text("version: 2\n")

    run, log, _ = make(tmp_path, ledger, hs, policies=policies, facts=Meddling([]))
    with pytest.raises(tb.PolicyChanged, match=f"helper-{target}"):
        run.run(ASSET, ORIGIN, RULE, hs)
    assert pushed == []
    assert ("origin.purge", ORIGIN) not in log
    events = [json.loads(x) for x in (tmp_path / "takeback/events.jsonl").read_text().splitlines()]
    assert events[-1]["event"] == "takeback.interrupted"
    assert not {"policy.loaded", "receipt.ready"} & {e["event"] for e in events}

    run.facts = FakeFacts(log)  # the retry copies the caller's file again
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "complete"
    assert "takeback.resumed" in names(report)
    assert sorted(pushed) == [(h.sandbox, data) for h, data in zip(hs, originals, strict=True)]


def test_a_policy_changed_after_the_push_is_restored_before_a_repush(tmp_path, ledger):
    hs = helpers(tmp_path)
    original = hs[0].replacement_policy.read_bytes()
    run, log, policies = make(tmp_path, ledger, hs)
    pushed = recording_pushes(policies)
    with_quarantine(run, lambda timeout: [])
    rebuild = run.facts.rebuild

    def meddle(helper):
        if helper.sandbox == "sb-0" and ("fact.rebuild", helper.helper_id) not in log:
            Path(helper.replacement_policy).write_text("version: 9\n")  # our saved copy
            policy = policies.policy[helper.sandbox]
            policy.version += 1
            policy.network_policies["picture"].CopyFrom(picture_rule())  # and a late grant
        return rebuild(helper)

    run.facts.rebuild = meddle
    report = run.run(ASSET, ORIGIN, RULE, hs)
    assert report.status == "complete"
    assert "quarantine.repushed" in names(report)
    restored = [e for e in report.events if e["event"] == "policy.copy_restored"]
    assert [e["helper"] for e in restored] == ["helper-0"]
    order = [sandbox for sandbox, _ in pushed]
    assert sorted(order[:2]) == ["sb-0", "sb-1"] and order[2:] == ["sb-0"]
    assert all(data == original for _, data in pushed)
    (receipt,) = [e for e in report.events if e["event"] == "receipt.ready"]
    assert receipt["helpers"]["helper-0"] == tb._digest(b"helper-0", b"sb-0", original)


def test_current_facts_after_resume_and_repush():
    def row(name, helper="a", **fields):
        return dict(event=name, helper=helper, **fields)

    kept = [row("fetch.denied", "b"), row("download.not_cut"), row("fetch.not_denied")]
    events = [
        {"event": "takeback.committed"},
        row("policy.loaded", "c"),
        row("download.cut", "c"),
        {"event": "takeback.resumed"},
        row("fetch.denied", "c"),
        row("policy.loaded"),
        row("policy.loaded", "b"),
        row("download.cut"),
        kept[0],
        row("quarantine.repushed"),
        row("download.not_cut", duplicate=True),
        kept[1],
        kept[2],
        row("policy.loaded", "unknown"),
        row("regrant.allowed", "unknown"),
        row("regrant.refused", unsupported=True),
    ]
    assert tb.current_facts(events, ["a", "b", "c"]) == kept
    assert tb.current_facts(events[4:], ["a", "b"]) == []


def test_a_newer_look_replaces_the_older_result_of_the_same_check():
    def row(name, **fields):
        return dict(event=name, helper="a", **fields)

    events = [{"event": "takeback.committed"}, row("policy.loaded"), row("download.cut")]
    denied, unsure = row("fetch.denied"), row("fetch.could_not_check")
    assert tb.current_facts([*events, denied, unsure], ["a"]) == [events[2], unsure]
    assert tb.current_facts([*events, unsure, denied], ["a"]) == [events[2], denied]
    assert tb.current_facts([*events, denied, unsure | dict(unsupported=True)], ["a"]) == [
        events[2]
    ]
