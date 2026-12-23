"""LP14b. Delay a real validation reply until the owner has committed the withdrawal."""

import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from threading import Event

import grpc
import pytest

from services.broker import settle
from services.broker.gateway import Gateway, _interceptor_config
from services.broker.takeback import GatewayPolicies, _grants
from services.guard import guard
from services.guard.gen import gateway_interceptor_pb2_grpc as rpc
from services.ledger import Ledger
from tests.live.gateway_fixture import ASSET, BASE, PICTURE, evidence, gateway
from tests.live.test_guard_matrix import pending

pytestmark = pytest.mark.live


class Relay(rpc.GatewayInterceptorServicer):
    """Forward the guard's response unchanged, inside the gateway's own deadline."""

    before_reply = None

    def __init__(self, channel):
        self.guard = rpc.GatewayInterceptorStub(channel)

    def Describe(self, request, context):
        return self.guard.Describe(request, timeout=min(10, context.time_remaining()))

    def Evaluate(self, request, context):
        result = self.guard.Evaluate(request, timeout=min(10, context.time_remaining()))
        if self.before_reply and request.method == "UpdateConfig" and result.allowed:
            action, self.before_reply = self.before_reply, None
            action(result.log_annotations["decision_id"])
        return result


class DelayedGateway(Gateway):
    def _start_guard(self, tls):
        super()._start_guard(tls)
        folder = self.state / "guard"
        channel = self.stack.enter_context(grpc.insecure_channel(f"unix://{folder}/guard.sock"))
        self.relay = Relay(channel)
        server = grpc.server(self.stack.enter_context(ThreadPoolExecutor(4)))
        rpc.add_GatewayInterceptorServicer_to_server(self.relay, server)
        endpoint = f"unix://{folder}/relay.sock"
        guard.bind_listener(server, endpoint)
        server.start()
        self.stack.callback(lambda: server.stop(0).wait(5))
        return _interceptor_config(endpoint)


class Readbacks(GatewayPolicies):
    def __init__(self, client):
        super().__init__(client.gw)
        self.record = client.record
        self.rows = []

    def effective(self, sandbox, **kwargs):
        got = super().effective(sandbox, **kwargs)
        left = _grants(got.policy, [PICTURE])
        self.rows.append((time.monotonic(), got.version, left))
        self.record("effective", version=got.version, grants=left, problem=got.problem)
        assert not got.problem
        return got


def check_agreement(rows, version):
    assert len(rows) >= 3 and rows[0][2] == ["picture"]
    first, second = rows[-2:]
    assert first[1:] == second[1:] == (version, [])
    assert second[0] - first[0] >= 2.0


def delayed_client(stack, tmp_path, record):
    def delayed(**options):
        gw = DelayedGateway(**options)
        gw.stack = stack
        return gw

    return stack.enter_context(gateway(tmp_path, record, gateway_type=delayed))


def test_late_commit(tmp_path):
    with evidence("test_late_commit") as record, ExitStack() as stack:
        client = delayed_client(stack, tmp_path, record)
        gw = client.gw
        name = "su-late"
        client.ledger.grant(ASSET)
        client.create(name)
        client.allow(name)
        floor = client.cut(name)
        readings = Readbacks(client)
        quarantine = settle.for_gateway(gw, readings, _grants, gw.state / "gateway.log")
        events = []

        def withdraw(decision):
            # The gateway cannot commit until it receives this particular allow.
            record("validated", decision=decision)
            with closing(Ledger(gw.guard_ledger)) as ledger:
                receipt = ledger.take_back(ASSET, rule=PICTURE)
            busy = quarantine.in_flight(5)
            record("withdraw", revision=receipt.revision, in_flight=busy)
            assert decision in busy
            events.append("withdraw")

        def observe(event, **fields):
            record(event, **fields)
            events.append(event)

        gw.relay.before_reply = withdraw
        assert client.write(name) == grpc.StatusCode.OK
        assert events == ["withdraw"] and client.ledger.list_withdrawn()
        record("committed")
        result = quarantine.settle(name, BASE, [PICTURE], observe, floor=floor)
        assert result == settle.SETTLED
        assert events == [
            "withdraw",
            "quarantine.late_grant_found",
            "quarantine.repushed",
            "quarantine.settled",
        ]
        version = readings.rows[-1][1]
        assert version > readings.rows[0][1] > floor
        check_agreement(readings.rows, version)
        assert quarantine.final_check(name, [PICTURE], floor=version) is None
        client.refused(name)


def check_blockers(events, rows, floor):
    assert events == [
        "quarantine.draft_rejected",
        "quarantine.write_in_flight",
        "quarantine.late_grant_found",
        "quarantine.repushed",
        "quarantine.settled",
    ]
    version = rows[-1][1]
    assert version > rows[0][1] > floor
    check_agreement(rows, version)
    return version


def test_quarantine_blockers(tmp_path):
    """Start settlement while the gateway still waits for the validation reply."""
    with evidence("test_quarantine_blockers") as record, ExitStack() as stack:
        client = delayed_client(stack, tmp_path, record)
        gw = client.gw
        name = "su-held"
        client.ledger.grant(ASSET)
        client.create(name)
        floor = client.read(name).version
        draft = pending(client, name)
        readings = Readbacks(client)
        quarantine = settle.for_gateway(gw, readings, _grants, gw.state / "gateway.log")

        def check_hold(reason):
            problem = quarantine.final_check(name, [PICTURE], floor=floor)
            record("final_check", reason=problem)
            assert problem == reason

        receipt = client.withdraw()
        assert quarantine.drafts.pending(name) == [draft]
        check_hold("a draft is pending")
        client.ledger.restore(ASSET, receipt.revision)
        validated, release = Event(), Event()
        decisions = []
        events = []

        def hold(decision):
            decisions.append(decision)
            validated.set()
            assert release.wait(10), "settlement did not see the held write"

        def observe(event, **fields):
            record(event, **fields)
            events.append(event)
            if event == "quarantine.draft_rejected":
                assert fields["chunk_id"] == draft and not readings.rows
            elif event == "quarantine.write_in_flight":
                assert fields["decisions"] == decisions and not readings.rows
                release.set()
            elif event == "quarantine.late_grant_found":
                check_hold("the grant came back")

        gw.relay.before_reply = hold
        with ThreadPoolExecutor(1) as pool:
            write = pool.submit(client.write, name)
            try:
                assert validated.wait(10), "guard did not validate the write"
                client.withdraw()
                check_hold("a write is in flight")
                result = quarantine.settle(name, BASE, [PICTURE], observe, floor=floor)
            finally:
                release.set()
            assert write.result() == grpc.StatusCode.OK

        assert result == settle.SETTLED
        version = check_blockers(events, readings.rows, floor)
        assert quarantine.drafts.pending(name) == [] and quarantine.in_flight(5) == []
        assert quarantine.final_check(name, [PICTURE], floor=version) is None
