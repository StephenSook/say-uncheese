"""OS12. Kill the worker during its plan read, then recover in a new sandbox."""

import signal
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from services.broker import rebuild
from services.card_intake.server import IntakeApp
from services.renderer_py import render as cards
from tests.live.gateway_fixture import (
    ASSET,
    PICTURE,
    TEMPLATE,
    WORKER,
    clean_card,
    evidence,
    gateway,
    intake,
    prepare,
)

pytestmark = pytest.mark.live


class HeldPlan(IntakeApp):
    """Stop before sending the picture plan. The worker cannot fetch the picture."""

    def __init__(self, root):
        super().__init__(root, socket_timeout=30)
        self.requested = threading.Event()
        self.release = threading.Event()

    def __call__(self, environ, start_response):
        body = super().__call__(environ, start_response)
        if environ["PATH_INFO"] == "/intake/interrupted/plan":
            self.requested.set()
            self.release.wait(timeout=15)
        return body


# The parent reports the wait status, so an unrelated CLI failure cannot count as a kill.
START = """
import subprocess, sys
from pathlib import Path
child = subprocess.Popen(sys.argv[1:])
Path("/sandbox/worker.pid").write_text(str(child.pid))
print(child.pid, child.wait(timeout=30))
"""
KILL = """
import os, signal
from pathlib import Path
pid = int(Path("/sandbox/worker.pid").read_text())
assert Path(f"/proc/{pid}/comm").read_text().strip() == "card-sealed"
os.kill(pid, signal.SIGKILL)
print(pid)
"""


def test_killed_helper(tmp_path):
    with (
        evidence("test_killed_helper") as record,
        gateway(tmp_path, record) as client,
        intake(HeldPlan(tmp_path / "cards")) as app,
    ):
        client.enable_creation_probe()
        name = "su-job"
        first = client.create(name)
        ledger = client.ledger
        prepare(ledger, ["interrupted"])
        client.allow(name)
        app.register("interrupted", name, PICTURE["path"], [TEMPLATE], first)
        with ThreadPoolExecutor(1) as pool:
            running = pool.submit(
                client.gw.exec, name, "python3", "-c", START, WORKER, "interrupted", TEMPLATE
            )
            try:
                assert app.requested.wait(timeout=30)
                (plan,) = app.requests("interrupted")
                assert plan["sandbox_match"] and plan["status"] == 200 and not running.done()
                kill = client.gw.exec(name, "python3", "-c", KILL)
                assert kill.returncode == 0
                pid = int(kill.stdout)
                result = running.result(timeout=10)
                record("interrupted", pid=pid, wait=result.stdout.strip(), plan=plan)
                assert result.returncode == 0
                assert result.stdout.strip() == f"{pid} {-signal.SIGKILL}"
                assert not app.cards("interrupted")
            finally:
                app.release.set()
        receipt = client.withdraw()
        client.delete(name)
        fresh = client.create(name)
        assert fresh != first
        client.refused(name)
        png = clean_card(client, app, name, fresh, "replacement")
        result = rebuild.rebuild_after(ledger, ASSET, receipt.revision, renderer=lambda _: png)
        (version,) = receipt.replacements
        record(
            "replacement", version=version, digest=ledger.version_digest(version), passed=result.K
        )
        assert result.N == result.K == 1 and result.F == result.unverified == 0
        assert ledger.manifest(version) == ()
        assert ledger.version_digest(version) == cards.digest(png)
        client.read(name)
