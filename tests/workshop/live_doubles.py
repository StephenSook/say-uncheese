"""In-process substitutes for the workshop's external services."""

from hashlib import sha256
from pathlib import Path
from threading import Event, Lock
from types import SimpleNamespace

from services.broker.grants import Approved, Shown
from services.broker.helpers import WARM_MESSAGE
from services.broker.openclaw_profile import ollama_route
from services.broker.takeback import Report
from services.workshop.config import Config
from tests.broker.test_helpers import FakeGateway, done, reply

HELPERS = ["helper-1", "helper-2", "helper-3"]
HOST = "pictures.example.org"
ORIGIN = "drawing" * 4
PHOTO = sha256(b"drawing").hexdigest()
WORKER = "/usr/local/libexec/say-uncheese/card-worker"


class Gateway(FakeGateway):
    def __init__(self, *, name, evidence, guard_ledger, port):
        super().__init__(log=f"x HTTP:GET [INFO] ALLOWED GET https://{HOST}/p/{ORIGIN}")
        self.name, self.evidence, self.guard_ledger, self.port = name, evidence, guard_ledger, port
        self.prefix = Path("/opt/example")
        self.state = evidence.parent
        self.decisions_since = (guard_ledger.with_name("decisions.jsonl"), 0)
        self.stops = []
        self.accepted = {h: Event() for h in HELPERS}

    def channel(self):
        raise AssertionError("Unexpected channel")

    def guard_alive(self):
        return True

    def start(self):
        return self

    def stop(self):
        self.stops.append(self.sandboxes.copy())
        self.sandboxes.clear()
        return {"errors": [], "state_removed": True}

    def leftover_containers(self):
        return ["left"]


class Profile:
    def __init__(self, *, gateway, model, image, base_policy):
        self.gateway, self.model, self.image, self.base_policy = gateway, model, image, base_policy
        self.names = {f"agent:main:{h}": [f"box-{h}"] for h in HELPERS}

    def build(self):
        self.built = True

    def sandboxes(self):
        return self.names

    def agent_turn(self, session, message, timeout):
        if message == WARM_MESSAGE:
            return done()
        assert self.gateway.accepted[session.split(":")[-1]].wait(4)
        return reply("CARD_READY")


class Approver:
    def __init__(self, channel, **options):
        self.gateway = channel.__self__
        self.options = options
        self.calls = {}
        self.lock = Lock()

    def pending(self, sandbox):
        return [
            Shown(chunk, "", "reviewed", sha256(chunk.encode()).hexdigest(), None, f"/p/{ORIGIN}")
            for chunk in ("first", "second")
        ]

    def approve(self, sandbox, chunk, digest, path):
        with self.lock:
            self.calls[sandbox] = (chunk, digest, path)
            self.gateway.accepted[sandbox.removeprefix("box-")].set()
        return Approved(7)


class Intake:
    def __init__(self, root):
        self.root = root
        self.lock = Lock()
        self.jobs = {}
        self.photo = PHOTO

    def register(self, job_id, helper, path, recipes, node):
        with self.lock:
            assert job_id not in self.jobs
            self.jobs[job_id] = helper, path, recipes, node

    def cards(self, job_id):
        with self.lock:
            helper, _, recipes, _ = self.jobs[job_id]
        path = self.root / job_id
        data = helper.encode()
        path.write_bytes(data)
        return [
            dict(
                path=str(path),
                photo_sha256=self.photo,
                card_sha256=sha256(data).hexdigest(),
                recipe_id=recipes[0],
            )
        ]


class OriginAdmin:
    def counters(self, asset):
        assert asset == ORIGIN
        return {"helpers": {}}


class TakeBack:
    def __init__(self, **options):
        self.options = options

    def run(self, asset, origin, rule, helpers):
        self.args = asset, origin, rule, helpers
        revision = self.options["ledger"].take_back(asset, rule=rule).revision
        return Report(asset, True, "incomplete", revision, [], [], [{"event": "receipt.ready"}])


def render(recipe):
    assert not recipe["assets"]
    return recipe["template"].encode()


def settings(root):
    return SimpleNamespace(
        config=Config(root, HOST, root / "evidence", workshops_max=2),
        image="sandbox:local",
        model=ollama_route(),
        admin=OriginAdmin(),
    )
