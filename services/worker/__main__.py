"""Run live workshops under the gateway account."""

import os
import signal
import socket
import sys
import time
from pathlib import Path


def _startup_failure(exc):
    print(f"startup {type(exc).__name__}", file=sys.stderr)
    raise SystemExit(1) from None


try:
    from services.picture.server import PictureApp

    from .server import WorkerServer
except Exception as exc:
    if __name__ != "__main__":
        raise
    _startup_failure(exc)


class SharedPictures(PictureApp):
    def put(self, asset_id, data):
        super().put(asset_id, data)
        # The setgid upload directory gives the file the picture service's group.
        fd = os.open(self._path(asset_id), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            os.fchmod(fd, 0o640)
        finally:
            os.close(fd)


def _credential(name):
    try:
        value = (Path(os.environ["CREDENTIALS_DIRECTORY"]) / name).read_text().strip()
        if value and "\x00" not in value:
            return value
    except (KeyError, OSError, UnicodeError):
        pass
    raise ValueError(f"Missing or invalid credential {name}.")


def picture_admin_token():
    # Read only the generated admin field, never evaluate the origin's env file.
    tokens = [
        line.partition("=")[2]
        for line in _credential("picture.env").splitlines()
        if line.startswith("PICTURE_ADMIN_TOKEN=")
    ]
    if len(tokens) != 1 or not tokens[0]:
        raise ValueError("Missing picture.env admin credential.")
    return tokens[0]


def load_credentials():
    if os.environ.get("SAY_UNCHEESE_ENVIRONMENT") != "live":
        raise ValueError("Set SAY_UNCHEESE_ENVIRONMENT=live to serve workshops.")
    if os.environ.get("SAY_UNCHEESE_MODEL_ROUTE") == "requesty":
        os.environ["REQUESTY_API_KEY"] = _credential("requesty-api-key")
    os.environ["PICTURE_ADMIN_TOKEN"] = picture_admin_token()


def _sweep_state():
    from services.broker.gateway import sweep_stale_state

    try:
        removed = sweep_stale_state()
    except Exception as exc:
        # Cleanup is best effort: never block startup, and print only the type.
        print(f"stale state sweep failed: {type(exc).__name__}", file=sys.stderr)
        return
    print(f"stale state removed: {removed}", file=sys.stderr)


def build_service():
    load_credentials()
    from .runtime import live_workshops

    service = live_workshops(on_locked=_sweep_state)
    service.origin = SharedPictures(service.config.origin_root)
    return service


def _notify_ready(address):
    if not address:
        return
    if address.startswith(b"@"):
        address = b"\0" + address[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sender:
        sender.sendto(b"READY=1", address)


def main():
    # Keep the Unix address as raw bytes and out of any child process.
    notify = os.environb.pop(b"NOTIFY_SOCKET", None)
    path = Path(os.environ["SAY_UNCHEESE_WORKER_SOCKET"])
    uid = int(os.environ["SAY_UNCHEESE_API_UID"])
    # Acquire the workshop lock before replacing any existing socket.
    started = time.monotonic()
    service = build_service()
    duration = time.monotonic() - started
    from .runtime import stop_workshops

    try:
        with WorkerServer(str(path), service, uid, bind_and_activate=False) as server:
            if path.is_symlink() or path.is_socket():
                path.unlink()
            server.server_bind()
            try:
                path.chmod(0o660)
                server.server_activate()
                signal.signal(signal.SIGTERM, signal.default_int_handler)
                _notify_ready(notify)
                print(f"build_service {duration:.3f}s", file=sys.stderr)
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
            finally:
                path.unlink(missing_ok=True)
    finally:
        stop_workshops(service)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        _startup_failure(exc)
