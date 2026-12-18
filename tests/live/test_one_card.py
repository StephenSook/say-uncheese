"""LP13 live: one real helper turn makes one card from the picture.

Needs Docker, the pinned OpenShell, the pinned OpenClaw with its OpenShell plugin, a local
model (Ollama, granite4:small-h by default) and the public picture origin. OpenShell never
lets an approved advisor proposal reach a private address, so the picture origin must be
public: it runs on the worker VM behind Caddy (deploy/), and this test reaches its admin
counters through an SSH forward. Set:

    SAY_UNCHEESE_PICTURE_HOST    public picture host, e.g. pictures.<vm>.sslip.io
    SAY_UNCHEESE_PICTURE_ASSET   asset id already put on that origin
    SAY_UNCHEESE_PICTURE_FILE    local copy of the same bytes (for its SHA-256)
    SAY_UNCHEESE_PICTURE_ADMIN   admin base URL through the forward, e.g. http://127.0.0.1:18090
    PICTURE_ADMIN_TOKEN          the origin's admin token

Run:
    SAY_UNCHEESE_LIVE=1 pytest tests/live/test_one_card.py -m live -q

Every attempt is kept under evidence/attempts/.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import urllib.request
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from wsgiref.simple_server import make_server

import pytest

from services.broker.gateway import Gateway
from services.broker.grants import Approver
from services.broker.helpers import CardJob, Decision, HelperRunner, origin_requests
from services.broker.openclaw_profile import HelperProfile, ollama_route
from services.card_intake.server import IntakeApp, _QuietHandler, _ThreadedServer
from services.ledger.ledger import Ledger
from tests.live.scripted import ScriptedProfile

pytestmark = pytest.mark.live

REPO = Path(__file__).resolve().parents[2]
IMAGE = "say-uncheese-sandbox:lp13"
MODEL = os.environ.get("SAY_UNCHEESE_LOCAL_MODEL", "granite4:small-h")
WORKER = "/usr/local/libexec/say-uncheese/card-worker"
NEEDED = (
    "SAY_UNCHEESE_PICTURE_HOST",
    "SAY_UNCHEESE_PICTURE_ASSET",
    "SAY_UNCHEESE_PICTURE_FILE",
    "SAY_UNCHEESE_PICTURE_ADMIN",
    "PICTURE_ADMIN_TOKEN",
)


@pytest.fixture(scope="module")
def origin() -> dict:
    missing = [name for name in NEEDED if not os.environ.get(name)]
    if missing:
        pytest.fail(f"set {', '.join(missing)} (see the module docstring)")
    data = Path(os.environ["SAY_UNCHEESE_PICTURE_FILE"]).read_bytes()
    return {
        "host": os.environ["SAY_UNCHEESE_PICTURE_HOST"],
        "asset": os.environ["SAY_UNCHEESE_PICTURE_ASSET"],
        "sha256": sha256(data).hexdigest(),
        "admin": os.environ["SAY_UNCHEESE_PICTURE_ADMIN"].rstrip("/"),
    }


def fixture_decider(shown) -> Decision:
    """Test fixture standing in for the person: accepts the job's own picture draft.

    The watcher only shows drafts for the job's path that passed the Approver's checks.
    The live product asks a person; every approval this makes is logged as a fixture.
    """
    return Decision(True, "test-fixture:live-one-card")


def counters(origin: dict):
    def read(asset_id: str) -> dict:
        req = urllib.request.Request(
            f"{origin['admin']}/admin/{asset_id}/counters",
            headers={"Authorization": f"Bearer {os.environ['PICTURE_ADMIN_TOKEN']}"},
        )
        with urllib.request.urlopen(req, timeout=15) as response:
            return json.load(response)

    return read


@pytest.fixture(scope="module")
def image(origin) -> str:
    subprocess.run(
        ["docker", "build", "-q", "-t", IMAGE,
         "--build-arg", f"PICTURE_HOST={origin['host']}", str(REPO / "sandbox")],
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
def stack(image, intake, origin, tmp_path_factory):
    work = tmp_path_factory.mktemp("lp13")
    gw = Gateway(name="su-lp13", evidence=work / "gateway")
    gw.start()
    prof = HelperProfile(
        gateway=gw,
        model=ollama_route(MODEL),
        image=image,
        base_policy=REPO / "policy/helper.base.yaml",
    )
    try:
        prof.build()
        with closing(Ledger(work / "ledger.sqlite")) as ledger:
            ledger.grant(origin["sha256"])
            approver = Approver(
                gw.channel,
                sandbox_workspace="default",
                picture_host=origin["host"],
                picture_port=443,
                worker_binary=WORKER,
                prover=gw.prefix / "bin/openshell-prover",
                boundary_base=REPO / "policy/boundary/no-photo.yaml",
            )
            yield HelperRunner(
                profile=prof,
                gateway=gw,
                intake=intake,
                ledger=ledger,
                approver=approver,
                counters=counters(origin),
                picture_host=origin["host"],
                evidence_root=REPO / "evidence/attempts",
                decide=fixture_decider,
            )
    finally:
        try:
            for names in prof.sandboxes().values():
                gw.sandboxes.extend(n for n in names if n not in gw.sandboxes)
        except Exception:  # noqa: BLE001 - teardown must still run
            pass
        report = gw.stop()
        (work / "teardown.json").write_text(json.dumps(report, indent=2, default=str))
        assert not report["errors"], report["errors"]
        assert not gw.leftover_containers()


def check(result, origin, before):
    assert result.errors == [], result.attempt
    assert result.approved, f"no single approved grant ({result.attempt})"
    assert result.picture_allow_lines == 1, result.attempt
    assert origin_requests(result.origin) - before == 1, result.attempt
    assert result.ledger_digest_matches, result.attempt
    card = result.cards[-1]
    assert card["photo_sha256"] == origin["sha256"] and card["recipe_id"] == "globe-v1"
    rows = [
        json.loads(x) for x in (Path(result.attempt) / "approvals.jsonl").read_text().splitlines()
    ]
    approved = [r for r in rows if r["event"] == "approved"]
    assert [r["decided_by"] for r in approved] == ["test-fixture:live-one-card"], result.attempt


def test_scripted_helper_makes_one_card_without_a_model(stack, origin, image):
    """The infrastructure alone: the two skills run by hand in a gateway-made sandbox."""
    runner = HelperRunner(
        profile=ScriptedProfile(
            stack.gateway, image, REPO / "policy/helper.base.yaml", REPO / "openclaw/skills"
        ),
        gateway=stack.gateway,
        intake=stack.intake,
        ledger=stack.ledger,
        approver=stack.approver,
        counters=stack.counters,
        picture_host=stack.picture_host,
        evidence_root=stack.evidence_root,
        decide=fixture_decider,
    )
    before = origin_requests(stack.counters(origin["asset"]))
    job = CardJob(
        job_id=f"lp13s-{os.getpid()}",
        helper_id="helper-s",
        session_key="agent:main:scripted",
        asset_id=origin["asset"],
        asset_sha256=origin["sha256"],
        recipe_id="globe-v1",
    )
    check(runner.make_card(job), origin, before)


def test_one_helper_turn_makes_one_card_from_the_picture(stack, origin):
    before = origin_requests(stack.counters(origin["asset"]))
    job = CardJob(
        job_id=f"lp13-{os.getpid()}",
        helper_id="helper-a",
        session_key="agent:main:helper-a",
        asset_id=origin["asset"],
        asset_sha256=origin["sha256"],
        recipe_id="globe-v1",
    )
    result = stack.make_card(job)
    # OpenClaw's own report of the prompt it sent: only our two workspace skills.
    turn = json.loads((Path(result.attempt) / "turn-card.json").read_text())
    entries = turn["meta"]["systemPromptReport"]["skills"]["entries"]
    assert sorted(e["name"] for e in entries) == ["make-card", "openshell-request-access"]
    check(result, origin, before)
