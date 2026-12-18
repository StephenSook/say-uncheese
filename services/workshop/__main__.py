"""Serve the visitor API and the private card intake in one process."""

import signal
from contextlib import closing
from threading import Thread
from wsgiref.simple_server import make_server

from services.api.app import ApiApp
from services.api.session import Sessions
from services.card_intake.server import IntakeApp, _QuietHandler, _ThreadedServer

from .config import LiveSettings
from .live import live_factory
from .service import Workshops


def _terminate(signum, frame):
    raise SystemExit(0)


def serve(settings: LiveSettings, *, facts_for) -> None:
    sessions = Sessions.from_env()
    intake = IntakeApp(settings.config.evidence_root / "intake", socket_timeout=30)
    factory = live_factory(settings, facts_for=facts_for, intake=intake)
    with make_server(
        settings.intake_host, settings.intake_port, intake, _ThreadedServer, _QuietHandler
    ) as server:
        thread = Thread(target=server.serve_forever, name="card-intake", daemon=True)
        thread.start()
        try:
            with closing(Workshops(settings.config, factory)) as workshops:
                app = ApiApp(workshops, sessions, settings.page_origin)
                previous = signal.signal(signal.SIGTERM, _terminate)
                try:
                    app.serve(settings.api_host, settings.api_port)
                finally:
                    signal.signal(signal.SIGTERM, previous)
        finally:
            server.shutdown()
            thread.join()


def _build_facts_for():
    raise SystemExit("Cannot start the workshop. The live facts adapter is unavailable.")


def main():
    facts_for = _build_facts_for()
    serve(LiveSettings.from_env(), facts_for=facts_for)


if __name__ == "__main__":
    main()
