"""Run a workshop on a private guarded gateway and a shared card intake."""

from __future__ import annotations

import json
import re
import secrets
from collections.abc import Callable
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from queue import SimpleQueue
from threading import Lock

from services.broker import settle
from services.broker.gateway import Gateway
from services.broker.grants import Approver, Shown
from services.broker.helpers import CardJob, Decision, HelperRunner
from services.broker.openclaw_profile import HelperProfile
from services.broker.takeback import Facts, GatewayPolicies, HelperBinding, TakeBack, still_granted
from services.card_intake.server import IntakeApp
from services.ledger import Denied, Ledger
from services.renderer_py import render, verify

from .environment import AccessRequest, CardOutcome, CardRequest, RebuildOutcome, TakeBackOutcome

POLICY = Path(__file__).resolve().parents[2] / "policy"
WORKER = "/usr/local/libexec/say-uncheese/card-worker"
SESSIONS = {f"helper-{i}": f"agent:main:helper-{i}" for i in range(1, 4)}
_FIRST_PORT = Gateway.port


def _grants(policy, rules):
    return [name for rule in rules for name in still_granted(policy, rule)]


class LiveEnvironment:
    def __init__(
        self,
        workshop_id: str,
        ledger_path: Path,
        settings,
        intake: IntakeApp,
        *,
        facts_for: Callable[[LiveEnvironment], Facts],
        ports: SimpleQueue[int] | None = None,
    ):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", workshop_id):
            raise ValueError("Invalid workshop id.")
        self.workshop_id = workshop_id
        self.ledger_path = ledger_path
        self.settings = settings
        self.intake = intake
        self.facts_for = facts_for
        self._ports = ports
        self.port = None
        self.evidence = settings.config.evidence_root / workshop_id
        self.gateway = None
        self.profile = None
        self._stop = None
        self._cleanup_lock = Lock()
        self._release_lock = Lock()
        self._released: dict[int, bytes] = {}

    def boot(self) -> list[str]:
        if self.gateway is not None or self._stop is not None:
            raise OSError("This workshop cannot start again.")
        try:
            self.evidence.mkdir(mode=0o700, parents=True, exist_ok=True)
            name = "su-" + sha256(self.workshop_id.encode()).hexdigest()[:24]
            self.port = self._ports.get_nowait() if self._ports is not None else _FIRST_PORT
            self.gateway = Gateway(
                name=name,
                evidence=self.evidence / "gateway",
                guard_ledger=self.ledger_path,
                port=self.port,
            )
            self.gateway.start()
            self.profile = HelperProfile(
                gateway=self.gateway,
                model=self.settings.model,
                image=self.settings.image,
                base_policy=POLICY / "helper.base.yaml",
            )
            self.profile.build()
            self.approver = Approver(
                self.gateway.channel,
                sandbox_workspace="default",
                picture_host=self.settings.config.picture_host,
                picture_port=443,
                worker_binary=WORKER,
                prover=self.gateway.prefix / "bin/openshell-prover",
                boundary_base=POLICY / "boundary/no-photo.yaml",
            )
            self.runner = HelperRunner(
                profile=self.profile,
                gateway=self.gateway,
                intake=self.intake,
                ledger=None,
                approver=self.approver,
                counters=self.settings.admin.counters,
                picture_host=self.settings.config.picture_host,
                evidence_root=self.evidence / "attempts",
                decide=lambda _: Decision(False, "missing-decider"),
            )
            return list(SESSIONS)
        except Exception as exc:
            self.teardown()
            raise OSError("Could not start the workshop.") from exc

    def make_card(
        self, job: CardRequest, on_request: Callable[[AccessRequest], Decision]
    ) -> CardOutcome:
        card = CardJob(
            job_id=secrets.token_hex(24),
            helper_id=job.helper,
            session_key=SESSIONS[job.helper],
            asset_id=job.origin_id,
            asset_sha256=job.asset_sha256,
            recipe_id=job.template,
        )

        def decide(draft: Shown) -> Decision:
            # Approver only admits GET for this host and binary. Never parse its summary.
            if draft.refusal or draft.path != card.picture_path:
                raise ValueError("Expected this job's reviewed picture draft.")
            return on_request(
                AccessRequest(
                    secrets.token_urlsafe(18),
                    job.helper,
                    "GET",
                    self.settings.config.picture_host,
                    draft.path,
                    WORKER,
                    draft.shown_sha256,
                )
            )

        result = self.runner.make_card(card, version=job.version, render=False, decide=decide)
        fetched = bool(result.cards and result.cards[-1].get("photo_sha256") == job.asset_sha256)
        return CardOutcome(
            result.card_bytes, fetched, result.errors[0] if result.errors else None, result.attempt
        )

    def render_plain(self, template: str) -> bytes:
        return render.render(render.approved_recipe(template))

    def take_back(self, asset_id: str, origin_id: str, helpers: list[str]) -> TakeBackOutcome:
        bindings = [
            HelperBinding(h, self.runner.sandbox_of(SESSIONS[h]), POLICY / "helper.base.yaml")
            for h in helpers
        ]
        policies = GatewayPolicies(self.gateway)
        quarantine = settle.for_gateway(
            self.gateway, policies, _grants, self.gateway.state / "gateway.log"
        )
        rule = dict(
            host=self.settings.config.picture_host,
            port=443,
            method="GET",
            path=f"/p/{origin_id}",
            binary=WORKER,
        )
        with closing(Ledger(self.ledger_path)) as ledger:
            broker = TakeBack(
                workshop_id=self.workshop_id,
                ledger=ledger,
                picture=self.settings.admin,
                policies=policies,
                facts=self.facts_for(self),
                guard_alive=self.gateway.guard_alive,
                evidence=self.evidence / "takeback",
                quarantine=quarantine,
            )
            return TakeBackOutcome.from_report(broker.run(asset_id, origin_id, rule, bindings))

    def _release(self, ledger, job, asset, revision):
        version = job.version
        if ledger.manifest(version) or job.card not in render.CARDS:
            raise Denied("Expected a clean picture card replacement.")
        recipe = render.approved_recipe(job.card)
        png = render.render(recipe)
        verdict = verify.verify(png, render.manifest(recipe, png), [asset])
        if not verdict.ok or verdict.release_png != png:
            raise Denied("Clean card check failed.")
        if job.stage == "render":
            ledger.render(version, lambda _: png)
        if ledger.version_digest(version) != sha256(png).hexdigest():
            raise Denied("Staged card differs from the clean render.")
        if job.stage != "deliver":
            ledger.collect(version)
        data = ledger.send(version, ledger.authorize(version, revision))
        ledger.record_release_check(version, data == png)
        if data == png:
            return data
        raise Denied("Released card differs from the clean render.")

    def rebuild(self, asset_id: str, withdrawal_revision: int) -> list[RebuildOutcome]:
        # Facts may run this first. A sent version cannot be sent again.
        with self._release_lock, closing(Ledger(self.ledger_path)) as ledger:
            rows = ledger.accounting(asset_id, withdrawal_revision)["rows"]
            jobs = {job.version: job for job in ledger.pending()}
            sent = {}
            for row in rows:
                version = row["replacement_version_id"]
                if row["status"] == "pending" and version in jobs:
                    try:
                        sent[version] = self._release(
                            ledger, jobs[version], asset_id, withdrawal_revision
                        )
                    except Exception:
                        # Keep processing other replacements. Publish only the recorded status.
                        continue
            outcomes = []
            for row in ledger.accounting(asset_id, withdrawal_revision)["rows"]:
                version, old = row["replacement_version_id"], row["old_version_id"]
                status = row["status"]
                if status == "passed" and row["release_check"] is True and version in sent:
                    self._released[version] = sent[version]
                if status == "passed" and version in self._released:
                    outcomes.append(RebuildOutcome(version, old, self._released[version]))
                else:
                    reason = status if status in ("failed", "pending") else "unverified"
                    outcomes.append(RebuildOutcome(version, old, None, reason))
            return outcomes

    def teardown(self) -> dict:
        # Workshops drains the helper threads before calling teardown.
        with self._cleanup_lock:
            if self._stop is not None:
                return self._stop
            self._stop = self._shutdown()
            if self._ports is not None and self.port is not None:
                self._ports.put(self.port)
            return self._stop

    def _shutdown(self):
        gateway = self.gateway
        if gateway is None:
            return {"errors": [], "leftover_containers": []}
        errors = []
        try:
            if self.profile is not None:
                for names in self.profile.sandboxes().values():
                    gateway.sandboxes.extend(n for n in names if n not in gateway.sandboxes)
        except Exception:
            errors.append("Could not list profile sandboxes.")
        try:
            report = gateway.stop()
        except Exception:
            report = {"errors": ["Could not stop the gateway."]}
        try:
            report["leftover_containers"] = gateway.leftover_containers()
        except Exception:
            errors.append("Could not list remaining containers.")
            report["leftover_containers"] = None
        report["errors"].extend(errors)
        try:
            gateway.evidence.mkdir(mode=0o700, parents=True, exist_ok=True)
            (gateway.evidence / "teardown.json").write_text(json.dumps(report, default=str))
        except OSError:
            report["errors"].append("Could not save teardown report.")
        return report


def live_factory(settings, *, facts_for: Callable[[LiveEnvironment], Facts], intake: IntakeApp):
    """Share one intake. Reserve a distinct gateway port for each running workshop."""
    if not callable(facts_for):
        raise TypeError("Supply a callable facts_for.")
    ports = SimpleQueue()
    end = _FIRST_PORT + settings.config.workshops_max
    if end > 65536:
        raise ValueError("Too many workshops for the available gateway ports.")
    for port in range(_FIRST_PORT, end):
        ports.put(port)

    def factory(workshop_id: str, ledger_path: Path) -> LiveEnvironment:
        return LiveEnvironment(
            workshop_id, ledger_path, settings, intake, facts_for=facts_for, ports=ports
        )

    return factory
