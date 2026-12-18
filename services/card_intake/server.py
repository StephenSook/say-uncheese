"""Render cards on the host. Only finished cards and manifests go to disk."""

import json
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from socketserver import ThreadingMixIn
from tempfile import TemporaryDirectory
from threading import Lock
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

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


def _read_body(stream, size):
    # A socket can block if we read past Content-Length. Only check for
    # extra bytes when the server has already buffered the whole request.
    if getattr(stream, "seekable", lambda: False)():
        start = stream.tell()
        end = stream.seek(0, os.SEEK_END)
        stream.seek(start)
        if end - start != size:
            return None
    data = stream.read(size)
    return data if len(data) == size else None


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


class IntakeApp:
    def __init__(self, root: Path, *, max_bytes=10 * 1024 * 1024):
        self.root = Path(root)
        self.max_bytes = max_bytes
        self.lock = Lock()
        self.jobs: dict[str, _Job] = {}

    def register(
        self, job_id: str, helper_id: str, picture_path: str | None, recipes: Iterable[str]
    ):
        if not isinstance(job_id, str) or not _JOB.fullmatch(job_id):
            raise ValueError("Invalid job_id.")
        if not isinstance(helper_id, str) or not _HELPER.fullmatch(helper_id):
            raise ValueError("Invalid helper_id.")
        if picture_path is not None and (
            not isinstance(picture_path, str) or not _PICTURE.fullmatch(picture_path)
        ):
            raise ValueError("Invalid picture_path.")
        job = _Job(helper_id, picture_path, frozenset(recipes))
        if not job.recipes.issubset(TEMPLATES):
            raise ValueError("Use only approved recipe ids.")
        with self.lock:
            if job_id in self.jobs:
                raise ValueError("Use a new job_id.")
            self.jobs[job_id] = job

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
        if helper != job.helper_id:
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
        try:
            body = _read_body(environ["wsgi.input"], size)
        except OSError:
            body = None
        if body is None:
            return _error(start_response, "Content-Length", "Match the number of bytes sent.")

        recipe = approved_recipe(recipe_id)
        sha = None
        if photo == "present":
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
        match = re.fullmatch(r"/intake/([^/]+)(/plan)?", environ["PATH_INFO"])
        if not match:
            return _response(start_response, "404 Not Found")
        job_id, plan = match.groups()
        if environ["REQUEST_METHOD"] != ("GET" if plan else "POST"):
            return _response(start_response, "405 Method Not Allowed")
        if not plan and not _JOB.fullmatch(job_id):
            return _error(start_response, "job_id", "Use a registered job id.")
        with self.lock:
            job = self.jobs.get(job_id)
        if job is None:
            return _response(start_response, "404 Not Found")
        if plan:
            data = {"job_id": job_id, "helper_id": job.helper_id, "picture_path": job.picture_path}
            return _response(start_response, "200 OK", data)
        try:
            return self._post(environ, start_response, job_id, job)
        except (OSError, ValueError):
            return _response(start_response, "500 Internal Server Error")

    def serve(self, host, port):
        with make_server(host, port, self, _ThreadedServer, _QuietHandler) as server:
            server.serve_forever()


class _ThreadedServer(ThreadingMixIn, WSGIServer):
    pass


class _QuietHandler(WSGIRequestHandler):
    def log_message(self, format, *args):
        pass


app = IntakeApp(Path(".run"))
serve = app.serve
