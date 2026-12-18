"""OS04 live: OpenShell cuts a helper's open picture download when its grant is withdrawn.

Runs the two arms of `eval/run_cut_pair.py` on one gateway, with the scripted helper (no
model), against the paced picture and background origins on the worker VM:

- ``withhold``: the origin closes to new requests and nothing is pushed. The open picture
  download must finish in full.
- ``push``: the origin closes the same way, then the helper gets a policy without the
  picture grant. OpenShell must close the open download (a stale-generation closure after
  ``CONFIG:LOADED``, fewer bytes than the file, the client closing first) while a
  background download in the same sandbox finishes and the sandbox keeps running.

Set the five LP13 variables (see tests/live/test_one_card.py) plus:

    SAY_UNCHEESE_PICTURE_ASSET_WITHHOLD  a second, unused picture id with the same bytes:
                                         a take-back is final, so each arm needs its own
    SAY_UNCHEESE_BACKGROUND_HOST    public background host, e.g. backgrounds.<vm>.sslip.io
    SAY_UNCHEESE_BACKGROUND_ASSET   asset id already put on that origin
    SAY_UNCHEESE_BACKGROUND_FILE    local copy of the same bytes
    SAY_UNCHEESE_BACKGROUND_ADMIN   admin base URL through a forward, e.g. http://127.0.0.1:18092
    BACKGROUND_ADMIN_TOKEN          the background origin's admin token

Run:
    SAY_UNCHEESE_LIVE=1 pytest tests/live/test_inflight_cut.py -m live -q

Both arm records are written to evidence/os04/<stamp>/pair.json beside the attempt folders.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
from contextlib import closing
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from wsgiref.simple_server import make_server

import pytest

from eval.run_cut_pair import Asset, digest, eval_policy, run_arm, sanitized
from services.broker.gateway import Gateway
from services.broker.grants import Approver
from services.broker.helpers import Decision, HelperRunner
from services.broker.origin import OriginAdmin
from services.card_intake.server import IntakeApp, _QuietHandler, _ThreadedServer
from services.ledger.ledger import Ledger
from tests.live.scripted import ScriptedProfile

pytestmark = pytest.mark.live

REPO = Path(__file__).resolve().parents[2]
IMAGE = "say-uncheese-sandbox:os04"
WORKER = "/usr/local/libexec/say-uncheese/card-worker"
KINDS = {"picture": "/p/", "background": "/b/"}


def _env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        pytest.fail(f"set {name} (see the module docstring)")
    return value


def _asset(kind: str, id_var: str = "") -> Asset:
    upper = kind.upper()
    data_sha256, size = digest(Path(_env(f"SAY_UNCHEESE_{upper}_FILE")))
    admin = OriginAdmin(
        _env(f"SAY_UNCHEESE_{upper}_ADMIN").rstrip("/"), _env(f"{upper}_ADMIN_TOKEN"), timeout=15
    )
    return Asset(
        host=_env(f"SAY_UNCHEESE_{upper}_HOST"),
        asset_id=_env(id_var or f"SAY_UNCHEESE_{upper}_ASSET"),
        data_sha256=data_sha256,
        size=size,
        admin=admin,
        prefix=KINDS[kind],
    )


def fixture_decider(shown) -> Decision:
    """Test fixture standing in for the person: accepts the job's own picture draft."""
    return Decision(True, "test-fixture:live-os04")


@pytest.fixture(scope="module")
def assets() -> dict[str, Asset]:
    found = {kind: _asset(kind) for kind in KINDS}
    found["picture-withhold"] = _asset("picture", "SAY_UNCHEESE_PICTURE_ASSET_WITHHOLD")
    for name in ("picture", "picture-withhold"):
        used = found[name].admin.counters(found[name].asset_id).get("helpers")
        if used:
            pytest.fail(f"{name}: the asset was already fetched; put a fresh id for each run")
    return found


@pytest.fixture(scope="module")
def image(assets) -> str:
    subprocess.run(
        ["docker", "build", "-q", "-t", IMAGE,
         "--build-arg", f"PICTURE_HOST={assets['picture'].host}", str(REPO / "sandbox")],
        check=True, capture_output=True, text=True, timeout=1800,
    )  # fmt: skip
    return IMAGE


@pytest.fixture(scope="module")
def intake(tmp_path_factory):
    app = IntakeApp(tmp_path_factory.mktemp("intake"), socket_timeout=30)
    server = make_server("127.0.0.1", 8091, app, _ThreadedServer, _QuietHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield app
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture(scope="module")
def stack(image, intake, assets, tmp_path_factory):
    work = tmp_path_factory.mktemp("os04")
    policy = eval_policy(
        REPO / "policy/helper.base.yaml", assets["background"].host, work / "os04.yaml"
    )
    gw = Gateway(name="su-os04", evidence=work / "gateway")
    gw.start()
    profile = ScriptedProfile(gw, image, policy, REPO / "openclaw/skills")
    try:
        ledger_path = work / "ledger.sqlite"
        with closing(Ledger(ledger_path)) as ledger:
            ledger.grant(assets["picture"].data_sha256)
            approver = Approver(
                gw.channel,
                sandbox_workspace="default",
                picture_host=assets["picture"].host,
                picture_port=443,
                worker_binary=WORKER,
                prover=gw.prefix / "bin/openshell-prover",
                boundary_base=REPO / "policy/boundary/no-photo.yaml",
            )
            runner = HelperRunner(
                profile=profile,
                gateway=gw,
                intake=intake,
                ledger=ledger,
                approver=approver,
                counters=assets["picture"].admin.counters,
                picture_host=assets["picture"].host,
                evidence_root=REPO / "evidence/attempts",
                decide=fixture_decider,
            )
            yield runner, policy, ledger_path
    finally:
        try:
            for names in profile.sandboxes().values():
                gw.sandboxes.extend(n for n in names if n not in gw.sandboxes)
        except Exception:  # noqa: BLE001 - teardown must still run
            pass
        report = gw.stop()
        (work / "teardown.json").write_text(json.dumps(report, indent=2, default=str))
        assert not report["errors"], report["errors"]
        assert not gw.leftover_containers()


def test_push_cuts_the_open_download_and_withhold_lets_it_finish(stack, assets):
    runner, policy, ledger_path = stack
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    records = {}
    for n, arm in enumerate(("withhold", "push")):
        records[arm] = run_arm(
            runner,
            arm=arm,
            picture=assets["picture-withhold" if arm == "withhold" else "picture"],
            background=assets["background"],
            withdrawn_policy=policy,
            ledger_path=ledger_path,
            n=n,
        )
    out = REPO / "evidence/os04" / stamp
    out.mkdir(parents=True, exist_ok=True)
    secrets = {
        assets["picture"].asset_id: "<picture-push>",
        assets["picture-withhold"].asset_id: "<picture-withhold>",
        assets["background"].asset_id: "<background>",
    }
    raw = json.dumps({arm: asdict(r) for arm, r in records.items()}, indent=2, default=str)
    (out / "pair.json").write_text(sanitized(raw, secrets, REPO))
    for arm, record in records.items():
        assert record.problems == [], f"{arm}: {record.problems} ({record.attempt})"
