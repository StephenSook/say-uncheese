"""Start the worker API with its guarded live environment."""

import os

from services.workshop.live import LiveEnvironment, LiveSettings
from services.workshop.service import Workshops

from .app import ApiApp
from .session import Sessions


def build_app() -> ApiApp:
    if os.environ.get("SAY_UNCHEESE_ENVIRONMENT") != "live":
        raise ValueError("Set SAY_UNCHEESE_ENVIRONMENT=live to serve workshops.")
    settings = LiveSettings.from_env()
    sessions = Sessions.from_env()
    service = Workshops(
        settings.config,
        lambda wid, path: LiveEnvironment(wid, path, settings),
        helper_count=settings.helper_count,
    )
    try:
        return ApiApp(service, sessions, os.environ.get("SAY_UNCHEESE_PAGE_ORIGIN", ""))
    except Exception:
        service.close()
        raise


def shutdown(app: ApiApp) -> None:
    app.service.close()
    # close() bounds its own wait so the service can retry slow cleanup.
    app.service._cleaner.join(timeout=1800)
    if app.service._cleaner.is_alive():
        raise RuntimeError("Workshop cleanup did not finish.")


def main() -> None:
    app = build_app()
    try:
        app.serve("127.0.0.1", 8080)
    finally:
        shutdown(app)


if __name__ == "__main__":
    main()
