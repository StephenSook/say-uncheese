"""The local API and the worker use the same live workshop factory."""

from services.workshop.live import LiveEnvironment, LiveSettings
from services.workshop.service import Workshops


def live_workshops(*, on_locked=None):
    settings = LiveSettings.from_env()
    return Workshops(
        settings.config,
        lambda wid, path: LiveEnvironment(wid, path, settings),
        helper_count=settings.helper_count,
        on_locked=on_locked,
    )


def stop_workshops(service):
    try:
        service.close()
    except BaseException as error:
        try:
            _wait_for_cleanup(service)
        except Exception as cleanup:
            error.add_note(f"Cleanup also failed ({type(cleanup).__name__}).")
        raise
    _wait_for_cleanup(service)


def _wait_for_cleanup(service):
    # close() bounds its own wait so the service can retry slow cleanup.
    service._cleaner.join(timeout=1800)
    if service._cleaner.is_alive():
        raise RuntimeError("Workshop cleanup did not finish.")
