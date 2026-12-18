"""LP14: the take-back runs in causal order, and the order is checked from its own events."""

from __future__ import annotations

import json
import subprocess
from contextlib import closing
from pathlib import Path

import pytest

from services.broker import takeback as tb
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
        self.fail_push = None
        self.stale = set()

    def push(self, sandbox, policy_path):
        if self.fail_push:
            raise self.fail_push
        self.pushes.append((sandbox, Path(policy_path).name))
        new = sb.SandboxPolicy(version=self.policy[sandbox].version + 1)
        if sandbox in self.keep:
            new.network_policies["picture"].CopyFrom(picture_rule())
        self.policy[sandbox] = new
        return new.version

    def effective(self, sandbox):
        if sandbox in self.stale:
            return self.policy[sandbox].version - 1, self.policy[sandbox]
        return self.policy[sandbox].version, self.policy[sandbox]


class FakePicture:
    def __init__(self, log):
        self.log = log
        self.fail_takeback = 0

    def takeback(self, asset_id):
        if self.fail_takeback:
            self.fail_takeback -= 1
            raise ConnectionError("origin unreachable")
        self.log.append(("origin.takeback", asset_id))

    def purge(self, asset_id):
        self.log.append(("origin.purge", asset_id))


class FakeFacts:
    def __init__(self, log, cut=True, fetch="denied", regrant="refused", rebuilt=True):
        self.log = log
        self.cut_ok, self.fetch, self.regrant, self.rebuilt = cut, fetch, regrant, rebuilt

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
        ledger=ledger,
        picture=FakePicture(log),
        policies=policies,
        facts=kw.pop("facts", None) or FakeFacts(log),
        guard_alive=kw.pop("guard_alive", lambda: True),
        evidence=tmp_path / "takeback",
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
    assert policies.pushes == [(h.sandbox, "helper.base.yaml") for h in hs]
    saved = [json.loads(x) for x in (tmp_path / "takeback/events.jsonl").read_text().splitlines()]
    assert [e["event"] for e in saved] == ev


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
        {"event": "download.cut", "helper": "a"},
        {"event": step},
        {"event": "fetch.denied", "helper": "a"},
        {"event": "regrant.refused", "helper": "a"},
        {"event": "card.rebuilt", "helper": "a"},
        {"event": "receipt.ready"},
    ]
    problems = tb.check_order(events, ["a"])
    assert any(step in p for p in problems), problems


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


def test_purge_is_refused_until_every_helper_has_its_three_facts(tmp_path, ledger):
    hs = helpers(tmp_path)
    run, log, _ = make(tmp_path, ledger, hs)
    run.commit(ASSET, ORIGIN, RULE)
    with pytest.raises(tb.OrderError):
        run.purge(ORIGIN, hs)
    assert ("origin.purge", ORIGIN) not in log


def test_a_second_take_back_changes_nothing(tmp_path, ledger):
    hs = helpers(tmp_path)
    run, log, policies = make(tmp_path, ledger, hs)
    run.run(ASSET, ORIGIN, RULE, hs)
    before = (len(log), len(policies.pushes))
    again = run.run(ASSET, ORIGIN, RULE, hs)
    assert not again.changed and again.status == "already_taken_back"
    assert names(again) == ["takeback.repeat"]
    assert (len(log), len(policies.pushes)) == before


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
    run, _, _ = make(tmp_path, ledger, hs, facts=facts)
    report = run.run(ASSET, ORIGIN, RULE, hs)
    ev = names(report)
    for name in ("download.not_cut", "fetch.not_denied", "regrant.allowed", "card.not_rebuilt"):
        assert name in ev
    assert report.status == "incomplete"
    assert tb.check_order(report.events, ["helper-0"]) == []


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
    def __init__(self, stdout, version=3):
        self.stdout, self.calls, self.requests = stdout, [], []
        self.version = version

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
                    reply = sb.GetSandboxConfigResponse(version=gateway.version)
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


def test_push_without_a_loaded_line_is_an_error(tmp_path):
    gw = FakeGateway("\u2713 Policy version 2 submitted (hash: edceea09edc6)\n")
    with pytest.raises(subprocess.CalledProcessError):
        tb.GatewayPolicies(gw).push("sb-0", tmp_path / "p.yaml")


def test_effective_reads_the_version_and_policy_of_the_named_sandbox():
    gw = FakeGateway(SET_OUTPUT, version=4)
    version, policy = tb.GatewayPolicies(gw, workspace="w1").effective("sb-0")
    assert version == 4 and tb.still_granted(policy, RULE) == ["picture"]
    ((path, request),) = gw.requests
    assert path.endswith("/GetSandboxConfig")
    assert (request.name, request.workspace_scope.workspace) == ("sb-0", "w1")


def saved(tmp_path):
    lines = (tmp_path / "takeback/events.jsonl").read_text().splitlines()
    return [json.loads(x) for x in lines]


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
    assert policies.pushes == [(h.sandbox, "helper.base.yaml") for h in hs]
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
