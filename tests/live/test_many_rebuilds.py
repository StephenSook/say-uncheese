"""OS06. Run separate replacement jobs on one receipt across three sandboxes."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import grpc
import pytest

from services.broker import rebuild
from services.card_intake.server import IntakeApp
from services.ledger import Ledger
from services.renderer_py import render as cards
from tests.live.gateway_fixture import (
    ASSET,
    TEMPLATE,
    clean_card,
    evidence,
    gateway,
    intake,
    prepare,
)

pytestmark = pytest.mark.live


def test_many_rebuilds(tmp_path):
    with (
        evidence("test_many_rebuilds") as record,
        gateway(tmp_path, record) as client,
        intake(IntakeApp(tmp_path / "cards", socket_timeout=30)) as app,
    ):
        names = [f"su-helper-{i}" for i in range(3)]
        nodes = {name: client.create(name) for name in names}
        assert len(set(nodes.values())) == len(names)
        ledger = client.ledger
        originals = prepare(ledger, [f"card-{i}" for i in range(20)])
        for name in names:
            client.allow(name)
        receipt = client.withdraw()
        jobs = ledger.pending()
        assert len(jobs) == len(originals)
        assert {j.version for j in jobs} == set(receipt.replacements)
        assert {j.replaces for j in jobs} == set(originals)
        start = threading.Barrier(len(jobs) + len(names), timeout=30)
        ready = {name: threading.Event() for name in names}

        def push(index, name):
            start.wait()
            time.sleep(index * 0.25)
            record("push", sandbox=name)
            client.cut(name)
            ready[name].set()

        def replace(index, job):
            name = names[index % len(names)]

            def render(recipe):
                assert recipe == cards.approved_recipe(TEMPLATE)
                assert ready[name].wait(timeout=130), "policy did not load"
                assert client.write(name) == grpc.StatusCode.PERMISSION_DENIED
                client.read(name)
                return clean_card(client, app, name, nodes[name], job.card)

            # Each worker owns one replacement and its SQLite connection.
            with closing(Ledger(client.gw.guard_ledger)) as db:
                start.wait()
                record("rebuild", sandbox=name, version=job.version)
                # This test draws with the Pillow renderer (see `expected` below).
                rebuild._rebuild(db, job, ASSET, render, receipt.revision, use_core=False)
                client.read(name)
                assert db.manifest(job.version) == ()
                record(
                    "released",
                    sandbox=name,
                    version=job.version,
                    digest=db.version_digest(job.version),
                )

        with ThreadPoolExecutor(start.parties) as pool:
            pushes = [pool.submit(push, i, n) for i, n in enumerate(names)]
            replacements = [pool.submit(replace, i, j) for i, j in enumerate(jobs)]
            for future in pushes + replacements:
                future.result()
        report = ledger.accounting(ASSET, receipt.revision)
        record("receipt", **{k: report[k] for k in ("N", "K", "F", "pending", "unverified", "D")})
        assert report["N"] == report["K"] == len(originals)
        assert report["F"] == report["pending"] == report["unverified"] == report["D"] == 0
        denied = [
            row
            for row in client.decisions()
            if row["binding_id"] == "validate-UpdateConfig" and row["decision"] == "deny"
        ]
        assert len(denied) == len(jobs)
        assert all(r["matched_rule_id"] == f"p-{receipt.revision}" for r in denied)
        expected = cards.digest(cards.render(cards.approved_recipe(TEMPLATE)))
        assert {ledger.version_digest(job.version) for job in jobs} == {expected}
        for name in names:
            client.read(name)
