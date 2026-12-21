"""Render cards on the host. Only finished cards and manifests go to disk.

Run a single process. The version lock works only in that process, and the
broker registers jobs in the same process. We drop photo bytes after each
request, but Python does not zero freed memory.
"""

import hmac
import json
import os
import re
import sys
import time
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from socketserver import ThreadingMixIn
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore, Lock
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from services.renderer_py.greetings import with_greeting
from services.renderer_py.render import (
    CARDS,
    TEMPLATES,
    approved_recipe,
    decode_photo,
    digest,
    grant,
    manifest,
    render,
)

_JOB = re.compile(r"[a-z0-9][a-z0-9-]{2,62}")
_HELPER = re.compile(r"[A-Za-z0-9_-]{1,64}")
_SANDBOX = re.compile(r"[0-9a-f]{12}")
_PICTURE = re.compile(r"/p/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")


def _response(start_response, status, data=None):
    body = json.dumps(data).encode() if data is not None else b""
    headers = [
        ("Cache-Control", "no-store"),
        ("Content-Type", "application/json"),
        ("Content-Length", str(len(body))),
    ]
    start_response(status, headers)
    return [body]


def _error(start_response, field, fix, status="400 Bad Request"):
    return _response(start_response, status, {"error": status, "field": field, "fix": fix})


def _write(path, data):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
        out.write(data)


def _versions(folder):
    return sorted(int(p.name) for p in folder.glob("*") if p.name.isdecimal())


@dataclass(frozen=True)
class _Job:
    helper_id: str
    picture_path: str | None
    recipes: frozenset[str]
    sandbox_id: str
    greeting: str | None


class IntakeApp:
    def __init__(
        self,
        root: Path,
        *,
        max_bytes=10 * 1024 * 1024,
        socket_timeout=None,
        acquire_timeout=30,
        request_wait=120,
    ):
        self.root = Path(root)
        self.max_bytes = max_bytes
        self.socket_timeout = socket_timeout
        self.acquire_timeout = acquire_timeout
        self.request_wait = request_wait
        self.slots = BoundedSemaphore(2)
        self.lock = Lock()
        self._jobs_lock = Lock()
        self.jobs: dict[str, _Job] = {}
        self._requests_lock = Lock()
        self._requests = deque(maxlen=500)

    def requests(self, job_id: str | None) -> list[dict]:
        with self._requests_lock:
            return [row.copy() for row in self._requests if row["job_id"] == job_id]

    def register(
        self,
        job_id: str,
        helper_id: str,
        picture_path: str | None,
        recipes: Iterable[str],
        sandbox_id: str,
        *,
        greeting: str | None = None,
    ):
        if not isinstance(job_id, str) or not _JOB.fullmatch(job_id):
            raise ValueError("Invalid job_id.")
        if not isinstance(helper_id, str) or not _HELPER.fullmatch(helper_id):
            raise ValueError("Invalid helper_id.")
        if picture_path is not None and (
            not isinstance(picture_path, str) or not _PICTURE.fullmatch(picture_path)
        ):
            raise ValueError("Invalid picture_path.")
        if not isinstance(sandbox_id, str) or not _SANDBOX.fullmatch(sandbox_id):
            raise ValueError("Invalid sandbox_id.")
        job = _Job(helper_id, picture_path, frozenset(recipes), sandbox_id, greeting)
        if not job.recipes.issubset(TEMPLATES):
            raise ValueError("Use only approved recipe ids.")
        if greeting is not None:
            if len(job.recipes) != 1:
                raise ValueError("Choose one card design for the greeting.")
            with_greeting(next(iter(job.recipes)), greeting)
        with self._jobs_lock:
            if job_id in self.jobs:
                raise ValueError("Use a new job_id.")
            self.jobs[job_id] = job

    def holds(self, job_id: str) -> bool:
        with self._jobs_lock:
            return job_id in self.jobs

    def cards(self, job_id: str) -> list[dict]:
        if not _JOB.fullmatch(job_id):
            raise ValueError("Invalid job_id.")
        folder = self.root / "jobs" / job_id
        records = []
        with self.lock:
            for version in _versions(folder):
                path = folder / str(version)
                data = json.loads((path / "manifest.json").read_bytes())
                recipe = data["recipe"]
                records.append(
                    {
                        "version": version,
                        "recipe_id": recipe["template"],
                        "card_sha256": data["png_sha256"],
                        "photo_sha256": recipe["assets"].get("photo"),
                        "path": str(path / "card.png"),
                    }
                )
        return records

    def _store(self, job_id, png, data):
        jobs = self.root / "jobs"
        folder = jobs / job_id
        with self.lock:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            jobs.mkdir(mode=0o700, exist_ok=True)
            folder.mkdir(mode=0o700, exist_ok=True)
            version = max(_versions(folder), default=0) + 1
            with TemporaryDirectory(dir=folder) as temp:
                stage = Path(temp)
                _write(stage / "card.png", png)
                _write(stage / "manifest.json", json.dumps(data).encode())
                stage.rename(folder / str(version))
            return version

    def _post(self, environ, start_response, job_id, job):
        helper = environ.get("HTTP_X_HELPER_ID", "")
        if not _HELPER.fullmatch(helper):
            return _error(start_response, "X-Helper-Id", "Send a valid helper id.")
        if not hmac.compare_digest(helper, job.helper_id):
            return _error(
                start_response, "X-Helper-Id", "Use the plan's helper id.", "403 Forbidden"
            )
        recipe_id = environ.get("HTTP_X_RECIPE_ID")
        if recipe_id not in job.recipes:
            return _error(start_response, "X-Recipe-Id", "Choose a recipe allowed for this job.")
        photo = environ.get("HTTP_X_PHOTO")
        if photo not in ("present", "none"):
            return _error(start_response, "X-Photo", "Send present or none.")
        if photo == "present" and (job.picture_path is None or recipe_id not in CARDS):
            return _error(start_response, "X-Photo", "Send none with an empty body.")
        if environ.get("CONTENT_TYPE", "").lower() != "application/octet-stream":
            return _error(start_response, "Content-Type", "Use application/octet-stream.")

        length = environ.get("CONTENT_LENGTH", "")
        if not length.isascii() or not length.isdecimal():
            return _error(start_response, "Content-Length", "Send the body size in bytes.")
        length = length.lstrip("0") or "0"
        if len(length) > len(str(self.max_bytes)) or int(length) > self.max_bytes:
            return _response(start_response, "413 Payload Too Large")
        size = int(length)
        if (photo == "present") != (size > 0):
            return _error(start_response, "Content-Length", "Send bytes only for a present photo.")
        if not self.slots.acquire(timeout=self.acquire_timeout):
            return _error(
                start_response, None, "Retry in a few seconds.", "503 Service Unavailable"
            )
        try:
            return self._create_card(
                environ["wsgi.input"], size, start_response, job_id, recipe_id, job.greeting
            )
        finally:
            self.slots.release()

    def _create_card(self, stream, size, start_response, job_id, recipe_id, greeting):
        # Reading past Content-Length can block. If the declared length cuts
        # the photo short, the decoder reports the error on the body.
        try:
            body = stream.read(size)
        except OSError:
            body = None
        if body is None or len(body) != size:
            return _error(start_response, "Content-Length", "Match the number of bytes sent.")

        recipe = (
            approved_recipe(recipe_id) if greeting is None else with_greeting(recipe_id, greeting)
        )
        sha = None
        if size:
            try:
                decode_photo(body).close()
            except Exception:
                # Image decoders raise several errors for malformed data and oversized images.
                return _error(start_response, "body", "Send a valid JPEG or PNG within the limit.")
            sha = digest(body)
            recipe = grant(recipe, sha)
            png = render(recipe, {sha: body})
        else:
            png = render(recipe)
        data = manifest(recipe, png)
        version = self._store(job_id, png, data)
        return _response(
            start_response,
            "201 Created",
            {
                "job_id": job_id,
                "recipe_id": recipe_id,
                "version": version,
                "card_sha256": data["png_sha256"],
                "photo_sha256": sha,
            },
        )

    def __call__(self, environ, start_response):
        started = time.monotonic()
        row = dict(
            start_monotonic=started,
            time=datetime.now(UTC).isoformat(),
            method=environ.get("REQUEST_METHOD"),
            kind="other",
            job_id=None,
            sandbox_match=None,
            status=500,
        )

        def respond(status, headers):
            result = start_response(status, headers)
            row["status"] = int(status.split()[0])
            return result

        try:
            return self._dispatch(environ, respond, row)
        except Exception as exc:
            print(type(exc).__name__, file=sys.stderr)
            return _response(
                start_response, "500 Internal Server Error", {"error": "internal error"}
            )
        finally:
            row["duration_ms"] = (time.monotonic() - started) * 1000
            with self._requests_lock:
                self._requests.append(row)

    def _dispatch(self, environ, start_response, row):
        match = re.fullmatch(r"/intake/([^/]+)(/plan)?", environ["PATH_INFO"])
        if not match:
            return _response(start_response, "404 Not Found")
        job_id, plan = match.groups()
        row["kind"] = "plan" if plan else "card"
        valid_id = _JOB.fullmatch(job_id)
        if valid_id:
            row["job_id"] = job_id
        with self._jobs_lock:
            job = self.jobs.get(job_id)
        sandbox = environ.get("HTTP_X_SANDBOX_ID", "")
        matched = (
            job is not None and sandbox.isascii() and hmac.compare_digest(sandbox, job.sandbox_id)
        )
        row["sandbox_match"] = matched if job is not None else None
        if environ["REQUEST_METHOD"] != ("GET" if plan else "POST"):
            return _response(start_response, "405 Method Not Allowed")
        if not plan and not valid_id:
            return _error(start_response, "job_id", "Use a registered job id.")
        if not matched:
            return _response(start_response, "404 Not Found")
        if plan:
            data = {"job_id": job_id, "helper_id": job.helper_id, "picture_path": job.picture_path}
            return _response(start_response, "200 OK", data)
        return self._post(environ, start_response, job_id, job)

    def serve(self, host, port):
        with make_server(host, port, self, _ThreadedServer, _QuietHandler) as server:
            server.serve_forever()


class _ThreadedServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


class _QuietHandler(WSGIRequestHandler):
    timeout = 30

    def setup(self):
        timeout = self.server.get_app().socket_timeout
        if timeout is not None:
            self.timeout = timeout
        super().setup()
        # The card worker cannot open a connection after it seals itself. So it opens this one
        # first, then downloads the picture, then sends the card. A quiet start is normal.
        self.connection.settimeout(self.server.get_app().request_wait)

    def parse_request(self):
        # The request has begun. From here a sender that stalls gets the short limit.
        self.connection.settimeout(self.timeout)
        return super().parse_request()

    def send_error(self, code, message=None, explain=None):
        # Early parse errors can leave the version at HTTP/0.9, which omits headers.
        self.request_version = self.protocol_version
        self.send_response(code)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format, *args):
        pass


app = IntakeApp(Path(".run"))
serve = app.serve
