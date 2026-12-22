"""Test double only. The product never uses this environment."""

import json
from contextlib import closing
from dataclasses import dataclass, field
from functools import cache
from hashlib import sha256
from pathlib import Path
from threading import Event, current_thread

from services.broker.takeback import STARTS, HelperBinding, TakeBack
from services.ledger import Ledger
from services.renderer_py.render import render
from services.workshop.environment import (
    AccessRequest,
    CardOutcome,
    TakeBackOutcome,
    read_rebuilds,
)


@cache
def clean_png(saved):
    return render(json.loads(saved))


@dataclass
class RecordingEnvironment:
    helpers: list[str]
    picture: bytes
    plain: dict[str, bytes]
    events: list[dict]
    status: str = "complete"
    boot_error: Exception | None = None
    calls: list = field(default_factory=list)
    decisions: dict = field(default_factory=dict)
    stopped: Event = field(default_factory=Event)
    stops: int = 0
    greetings: dict[str, str] = field(default_factory=dict)
    path: Path = field(init=False)
    wid: str = field(init=False)

    def factory(self, workshop_id, path):
        self.wid = workshop_id
        self.path = path
        self.calls.append(("create", workshop_id))
        return self

    def open_chat(self, token):
        self.calls.append(("open_chat",))

    def owner_model_check(self):
        self.calls.append(("owner_model_check",))
        return {"passed": True, "model": "scripted", "elapsed_ms": 0}

    def owner_ready(self):
        return True, ""

    def boot(self):
        self.calls.append(("boot",))
        if self.boot_error:
            raise self.boot_error
        return self.helpers.copy()

    def make_card(self, job, on_request):
        self.calls.append(("make", job, current_thread()))
        if job.helper not in self.decisions:
            request = AccessRequest(
                f"draft-{self.wid}-{job.helper}",
                job.helper,
                "GET",
                "picture.example.org",
                f"/p/{job.origin_id}",
                "/bin/worker",
                sha256(job.helper.encode()).hexdigest(),
            )
            self.decisions[job.helper] = on_request(request)
        if not self.decisions[job.helper].approve:
            return CardOutcome(None, False, "declined", job.helper)
        return CardOutcome(self.picture, True, None, job.helper)

    def render_plain(self, template):
        self.calls.append(("plain", template))
        return self.plain[template]

    def take_back(self, asset_id, origin_id, helpers, on_event=lambda row: None):
        TakeBack._check_helpers([HelperBinding(h, h, self.path) for h in helpers])
        self.calls.append(("take_back", asset_id, origin_id, helpers))
        with closing(Ledger(self.path)) as ledger:
            withdrawal = ledger.take_back(asset_id)
        scope = dict(workshop=self.wid, revision=withdrawal.revision, asset=asset_id)
        events = [scope | row for row in self.events]
        # The broker reports only what this run adds, never the attempts that it read back.
        own = [row for row in events if scope.items() <= row.items()]
        starts = [i for i, row in enumerate(own) if row["event"] in STARTS]
        for row in own[max(starts, default=0) :]:
            on_event(row)
        return TakeBackOutcome(withdrawal.revision, self.status, events)

    def rebuild(self, asset_id, withdrawal_revision):
        self.calls.append(("rebuild", asset_id, withdrawal_revision))
        delivered = {}
        with closing(Ledger(self.path)) as ledger:
            rows = ledger.accounting(asset_id, withdrawal_revision)["rows"]
            versions = {row["replacement_version_id"] for row in rows}
            for job in ledger.pending():
                if job.version not in versions:
                    continue
                if job.stage == "render":
                    saved = ledger.pinned_recipe(job.card, asset_id)
                    ledger.render(job.version, lambda _, saved=saved: clean_png(saved))
                if job.stage != "deliver":
                    ledger.collect(job.version)
                fence = ledger.authorize(job.version, ledger.revision)
                delivered[job.version] = ledger.send(job.version, fence)
            return read_rebuilds(ledger, asset_id, withdrawal_revision, delivered)

    def stop_turns(self):
        self.stops += 1

    def teardown(self):
        self.calls.append(("teardown",))
        self.stopped.set()
        return {}
