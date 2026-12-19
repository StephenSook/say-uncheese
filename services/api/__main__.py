"""Serve the API with a private worker or a local live environment."""

import os
from pathlib import Path

from .app import ApiApp
from .remote import RemoteWorkshops
from .session import Sessions


def build_app() -> ApiApp:
    if os.environ.get("SAY_UNCHEESE_ENVIRONMENT") != "live":
        raise ValueError("Set SAY_UNCHEESE_ENVIRONMENT=live to serve workshops.")
    origin = os.environ.get("SAY_UNCHEESE_PAGE_ORIGIN", "")
    path = os.environ.get("SAY_UNCHEESE_WORKER_SOCKET")
    if path is not None:
        if not path.strip():
            raise ValueError("Set SAY_UNCHEESE_WORKER_SOCKET to a socket path or unset it.")
        directory = os.environ.get("CREDENTIALS_DIRECTORY")
        if directory:
            try:
                sessions = Sessions((Path(directory) / "session-key").read_bytes())
            except (OSError, ValueError):
                raise ValueError("Missing or invalid credential session-key.") from None
        else:
            sessions = Sessions.from_env()
        return ApiApp(RemoteWorkshops(path), sessions, origin)

    from services.worker.runtime import live_workshops

    sessions = Sessions.from_env()
    service = live_workshops()
    try:
        return ApiApp(service, sessions, origin)
    except Exception:
        service.close()
        raise


def shutdown(app: ApiApp) -> None:
    if isinstance(app.service, RemoteWorkshops):
        return
    from services.worker.runtime import stop_workshops

    stop_workshops(app.service)


def main() -> None:
    app = build_app()
    try:
        app.serve("127.0.0.1", 8080)
    finally:
        shutdown(app)


if __name__ == "__main__":
    main()
