"""Run on the picture worker with the one-card live settings.

The workshop puts a new test drawing in the origin's state directory. Set
SAY_UNCHEESE_ORIGIN_ROOT if it differs from the deployed picture service root.
The pre-existing one-card asset is never withdrawn. No model runs.
"""

import json
import os
import secrets
import time
from contextlib import closing
from functools import cached_property
from hashlib import sha256
from pathlib import Path

import grpc
import pytest

from services.api.app import ApiApp
from services.api.session import Sessions
from services.broker.helpers import WARM_MESSAGE
from services.broker.openclaw_profile import SKILLS, ollama_route
from services.broker.origin import OriginAdmin
from services.broker.takeback import GatewayPolicies, Observation, still_granted
from services.guard.gen import datamodel_pb2 as dm
from services.guard.gen import openshell_pb2 as api
from services.guard.gen import openshell_pb2_grpc as rpc
from services.ledger import Ledger
from services.workshop import live
from services.workshop.config import Config, LiveSettings
from services.workshop.service import Workshops
from tests.api.test_app import ORIGIN, call, workshop
from tests.api.test_images import PNG
from tests.live import test_one_card
from tests.live.scripted import ScriptedProfile

image = test_one_card.image
intake = test_one_card.intake
origin = test_one_card.origin

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.environ.get("CI") != "true"
        and (
            os.environ.get("SAY_UNCHEESE_LIVE") != "1"
            or not all(os.environ.get(name) for name in test_one_card.NEEDED)
        ),
        reason="Set the one-card live environment on the picture worker.",
    ),
]


class WorkshopProfile(ScriptedProfile):
    """Create each sandbox once, before concurrent jobs start."""

    def __init__(self, *, gateway, model, image, base_policy):
        super().__init__(gateway, image, base_policy, SKILLS)

    def build(self):
        for session in live.SESSIONS.values():
            super().agent_turn(session, WARM_MESSAGE)

    def agent_turn(self, session_key, message, timeout_s=600):
        if message == WARM_MESSAGE:
            return self.gw.exec(self.names[session_key], "uname", "-n")
        return super().agent_turn(session_key, message, timeout_s)


class WorkshopFacts:
    """Test only. Observe the scripted jobs on this workshop's gateway."""

    def __init__(self, env):
        self.env = env
        self.gateway = env.gateway
        self.asset = sha256(PNG).hexdigest()
        self.before = {}
        self.push = {}

    @cached_property
    def rule(self):
        # TakeBack commits between constructing Facts and calling before_push.
        with closing(Ledger(self.env.ledger_path)) as ledger:
            [rule] = ledger.list_withdrawn()
        assert rule["asset_id"] == self.asset
        return rule

    @property
    def revision(self):
        return self.rule["withdrawal_revision"]

    def before_push(self, helper):
        origin_id = self.rule["path"].removeprefix("/p/")
        counts = self.env.settings.admin.counters(origin_id)
        self.before[helper.helper_id] = counts["helpers"][helper.helper_id]
        got = GatewayPolicies(self.gateway).effective(helper.sandbox)
        assert not got.problem
        [name] = still_granted(got.policy, self.rule)
        push = api.UpdateConfigRequest(
            sandbox=helper.sandbox, workspace_scope=dm.WorkspaceSelector(workspace="default")
        )
        add = push.merge_operations.add().add_rule
        add.rule_name = name
        add.rule.CopyFrom(got.policy.network_policies[name])
        self.push[helper.helper_id] = push

    def cut(self, helper):
        counts = self.before[helper.helper_id]
        assert counts["requests"] == counts["completed"] == 2
        return Observation("none_open", counts)

    def denial(self, helper):
        intake = self.env.intake
        with intake.lock:
            job_id, plan = next(
                (key, job)
                for key, job in intake.jobs.items()
                if job.helper_id == helper.helper_id and job.picture_path == self.rule["path"]
            )
        [recipe] = plan.recipes
        result = self.gateway.exec(helper.sandbox, live.WORKER, job_id, recipe)
        assert result.stdout.strip() == "NO_ACCESS"
        decisions, _ = self.gateway.decisions_since
        offset = decisions.stat().st_size
        with self.gateway.channel() as channel, pytest.raises(grpc.RpcError) as failure:
            rpc.OpenShellStub(channel).UpdateConfig(self.push[helper.helper_id], timeout=20)
        assert failure.value.code() == grpc.StatusCode.PERMISSION_DENIED
        [row] = [
            item
            for line in decisions.read_bytes()[offset:].splitlines()
            if (item := json.loads(line))["binding_id"] == "validate-UpdateConfig"
        ]
        assert row["decision"] == "deny" and row["matched_rule_id"] == f"p-{self.revision}"
        return (
            Observation("denied", {"job": job_id, "worker": result.stdout.strip()}),
            Observation("refused", {"decision": row["decision_id"]}),
        )

    def rebuild(self, helper):
        results = self.env.rebuild(self.asset, self.revision)
        assert results and all(item.card_bytes and not item.reason for item in results)
        return Observation("rebuilt", {"workshop_replacements": [r.version for r in results]})


def exercise(workshops, timeout):
    app = ApiApp(workshops, Sessions(secrets.token_bytes(32)), ORIGIN)
    base, auth = workshop(app)

    def post(step, **fields):
        return call(app, "POST", base + step, auth=auth, body=json.dumps(fields).encode())[1]

    def get(step):
        return call(app, "GET", base + step, auth=auth)[1]

    call(app, "POST", base + "/picture", auth=auth, body=PNG, CONTENT_TYPE="image/png")
    assert post("/grant") == {"granted": True}
    deadline = time.monotonic() + timeout
    after = 0
    approved = set()
    made = set()
    while len(made) < 6 and time.monotonic() < deadline:
        for line in get(f"/events?after={after}&wait=5"):
            event = json.loads(line)
            after, data = event["seq"], event["data"]
            if event["name"] == "access.requested":
                assert post("/approve", request=data["request"]) == {"approved": True}
                approved.add(data["helper"])
            if event["name"] == "card.made":
                made.add(data["card"])
                if len(made) == 6:
                    break
        state = get("/receipt")["state"]
        assert state != "failed"
        if state == "ready":
            break
    assert approved == set(live.SESSIONS) and len(made) == 6
    workshops.wait_for_jobs(base.split("/")[-1], 10)
    outcome = post("/takeback")
    receipt = get("/receipt")
    assert receipt["state"] == "done" and receipt["takeback"] == outcome["status"]
    assert receipt["N"] == receipt["K"] == 5 and receipt["S"] == 1 and receipt["D"] == 0
    for row in receipt["rows"]:
        assert row["release_check"] is True
        assert get(f"/cards/c{row['replacement_version_id']}").startswith(b"\x89PNG")
    assert json.loads(list(get("/events?wait=0"))[-1])["name"] == "receipt.ready"
    return receipt


def test_scripted_workshop(monkeypatch, tmp_path, image, intake, origin):
    root = Path(os.environ.get("SAY_UNCHEESE_ORIGIN_ROOT", "/opt/say-uncheese/state/picture"))
    config = Config(root, origin["host"], tmp_path / "evidence")
    admin = OriginAdmin.from_env()
    monkeypatch.delenv("PICTURE_ADMIN_TOKEN")
    settings = LiveSettings(
        config, ollama_route(), image, admin, "127.0.0.1", 8091, "127.0.0.1", 8080, ORIGIN
    )
    monkeypatch.setattr(live, "HelperProfile", WorkshopProfile)
    factory = live.live_factory(settings, intake=intake, facts_for=WorkshopFacts)
    with closing(Workshops(config, factory)) as workshops:
        assert exercise(workshops, timeout=1200)["takeback"] == "complete"
    [path] = config.evidence_root.glob("*/gateway/teardown.json")
    report = json.loads(path.read_bytes())
    assert not report["errors"] and report["leftover_containers"] == []
