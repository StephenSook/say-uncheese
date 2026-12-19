"""The local API and the worker use the same live workshop factory."""

from services.workshop.live import LiveEnvironment, LiveSettings
from services.workshop.service import Workshops


def live_workshops():
    settings = LiveSettings.from_env()
    return Workshops(
        settings.config,
        lambda wid, path: LiveEnvironment(wid, path, settings),
        helper_count=settings.helper_count,
    )


def stop_workshops(service):
    service.close()
    # close() bounds its own wait so the service can retry slow cleanup.
    service._cleaner.join(timeout=1800)
    if service._cleaner.is_alive():
        raise RuntimeError("Workshop cleanup did not finish.")
