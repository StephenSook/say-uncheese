"""LP14b. Delay a real validation reply until the owner has committed the withdrawal."""

import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing

import grpc
import pytest

from services.broker import settle
from services.broker.gateway import Gateway, _interceptor_config
from services.broker.takeback import GatewayPolicies, _grants
from services.guard import guard
from services.guard.gen import gateway_interceptor_pb2_grpc as rpc
from services.ledger import Ledger
from tests.live.gateway_fixture import ASSET, BASE, PICTURE, evidence, gateway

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


def test_late_commit(tmp_path):
    with evidence("test_late_commit") as record, ExitStack() as stack:

        def delayed(**options):
            gw = DelayedGateway(**options)
            gw.stack = stack
            return gw

        client = stack.enter_context(gateway(tmp_path, record, gateway_type=delayed))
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
