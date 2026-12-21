"""HO05. A local restart-on-failure supervisor for the guard child alone."""

import signal
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import grpc
import pytest

from tests.live.gateway_fixture import ASSET, evidence, gateway, restart
from tests.live.test_guarded_gateway import assert_refusal

pytestmark = pytest.mark.live

# How long the supervisor holds the restart for an unanswered first re-grant.
HOLD_S = 3


def test_guard_supervision(tmp_path):
    with evidence("test_guard_supervision") as record, gateway(tmp_path, record) as client:
        gw = client.gw
        name = "su-supervise"
        client.ledger.grant(ASSET)
        client.create(name)
        client.allow(name)
        client.withdraw()
        client.cut(name)
        client.refused(name)
        old = gw._guard
        dead = threading.Event()
        sent = threading.Event()
        answered = threading.Event()
        decisions, _ = gw.decisions_since
        log = gw.state / "gateway.log"

        def supervise():
            assert old.wait(timeout=10) == -signal.SIGKILL
            stopped = time.monotonic_ns()
            dead.set()
            # Restart only after the first re-grant was sent and then answered or held for
            # HOLD_S, so that request reaches the gateway while no guard runs, by construction.
            assert sent.wait(timeout=10), "the first re-grant was never sent"
            held = not answered.wait(timeout=HOLD_S)
            started = time.monotonic_ns()
            pid = restart(gw)
            ready = time.monotonic_ns()
            record(
                "restart",
                old_pid=old.pid,
                pid=pid,
                stopped_ns=stopped,
                started_ns=started,
                ready_ns=ready,
                held=held,
                gap_ms=(ready - stopped) / 1e6,
            )
            assert pid != old.pid
            return started

        with ThreadPoolExecutor(1) as pool:
            monitor = pool.submit(supervise)
            old.kill()
            assert dead.wait(timeout=10)
            for index in range(2):
                offset = log.stat().st_size
                before = decisions.stat().st_size
                if index == 0:
                    first = time.monotonic_ns()
                    sent.set()
                status = client.write(name)
                if index == 0:
                    answered.set()
                assert status == grpc.StatusCode.PERMISSION_DENIED
                rows = client.decisions(before)
                if rows:
                    # The new guard answered before the gateway gave up.
                    (row,) = rows
                    assert (
                        row["decision"] == "deny" and row["binding_id"] == "validate-UpdateConfig"
                    )
                    assert row["matched_rule_id"] == f"p-{client.ledger.revision}"
                else:
                    assert_refusal(gw.state, offset, status, None)
                client.read(name)
            # The restart began only after the first re-grant was sent, so it ran in the gap.
            assert first < monitor.result(), "missed the restart gap"
        assert gw.guarded
        client.refused(name)
        client.allow(name, "/p/other")
        client.read(name)
