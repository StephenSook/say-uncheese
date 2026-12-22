"""Run one visitor's workshop against the guarded OpenShell gateway."""

import errno
import fcntl
import json
import logging
import math
import os
import re
import secrets
import shutil
import sqlite3
import stat
import subprocess
import time
from collections import defaultdict, deque
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass, replace
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from typing import Self
from wsgiref.simple_server import make_server

import yaml

from services.broker import settle
from services.broker.control_policy import PolicyError, control_policy
from services.broker.deny_rule import ORIGIN_ID, replacement_policy
from services.broker.gateway import (
    Gateway,
    GatewayError,
    child_env,
    default_prefix,
    remove_sandbox_containers,
)
from services.broker.grants import Approver
from services.broker.helpers import (
    Attempt,
    CardJob,
    Decision,
    HelperRunner,
    origin_requests,
)
from services.broker.openclaw_profile import (
    DEFAULT_PROXY_PORT,
    HelperProfile,
    ModelRoute,
    ProfileError,
    ollama_route,
    requesty_route,
    route_key,
    write_session,
)
from services.broker.origin import OriginAdmin, OriginError, OriginTimeout
from services.broker.rebuild import rebuild_after, verified_replacement
from services.broker.takeback import (
    GatewayPolicies,
    HelperBinding,
    TakeBack,
    _grants,
    _write_private,
)
from services.broker.telegram import OwnerChannel
from services.card_intake.server import IntakeApp, _QuietHandler, _ThreadedServer
from services.evidence.collector import WORKER
from services.guard.gen import openshell_pb2 as api
from services.guard.gen import openshell_pb2_grpc as rpc
from services.ledger import Ledger
from services.model_proxy import ModelProxy, proxy
from services.picture.server import PictureApp
from services.renderer_py.greetings import check
from services.renderer_py.render import CARDS, approved_recipe, render
from services.workshop.hosted_models import HOSTED_FALLBACKS, HOSTED_MODEL

from .config import Config
from .environment import (
    AccessRequest,
    CardOutcome,
    CardRequest,
    PartialBoot,
    RebuildOutcome,
    TakeBackOutcome,
    read_rebuilds,
)
from .live_facts import SCENE_BACKGROUND_DONE, LiveFacts, background_done

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class OriginPicture:
    admin: OriginAdmin

    def takeback(self, asset_id: str) -> None:
        self.admin.takeback(asset_id)

    def purge(self, asset_id: str, *, timeout: float) -> None:
        if not math.isfinite(timeout) or timeout <= 0:
            raise TimeoutError("No time left for deletion")
        try:
            self.admin.purge(asset_id, timeout=timeout)
        except OriginTimeout:
            # Only an expired budget before dispatch proves that nothing ran.
            # Retain the broker's intent so a retry repeats the idempotent POST.
            raise OriginError("Purge outcome unknown") from None


@dataclass(frozen=True)
class _ToldPicture(OriginPicture):
    """Close the origin, then tell each helper's plugin which picture was taken back."""

    profiles: dict[str, HelperProfile]
    revision: Callable[[], int]

    def takeback(self, asset_id: str) -> None:
        super().takeback(asset_id)
        for helper, profile in self.profiles.items():
            try:
                # The bare id too, so an encoded or rebuilt address cannot slip past the path.
                profile.withdraw(self.revision(), ["/p/" + asset_id, asset_id])
            except Exception as exc:  # noqa: BLE001 - OpenShell is the boundary, not the plugin
                _LOG.warning(
                    "Helper plugin not told about the withdrawal (%s, %s).",
                    helper,
                    type(exc).__name__,
                )


_POLICY = Path(__file__).resolve().parents[2] / "policy"
_INVALID_SCENE = "Invalid core scene policy."


def _port(value, prefix):
    port = value.removeprefix(prefix)
    if not value.startswith(prefix) or not port.isdecimal() or not 0 < int(port) <= 65535:
        raise ValueError(f"Expected {prefix} followed by a port.")
    return int(port)


def _check_cli(cli: Path) -> None:
    try:
        info = cli.stat()
        linked = any(part.is_symlink() for part in (cli, *cli.parents))
    except OSError:
        raise ValueError("Set SAY_UNCHEESE_GATEWAY_CLI to an existing executable.") from None
    if (
        not cli.is_absolute()
        or linked
        or not stat.S_ISREG(info.st_mode)
        or not os.access(cli, os.X_OK)
        or info.st_uid not in (0, os.getuid())
        or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
    ):
        raise ValueError(
            "Set SAY_UNCHEESE_GATEWAY_CLI to an absolute executable file owned by you or root. "
            "Use a path without symlinks. Remove group and world write access."
        )


def _build_id(config: Config) -> str:
    # Pin the release at API startup. Local checkouts have no deployed RELEASE file.
    version = PictureApp(config.origin_root).version.decode("ascii")
    if version == "unknown":
        version = subprocess.check_output(
            ["git", "rev-parse", "--verify", "HEAD"],
            cwd=_POLICY.parent,
            env=child_env(),
            text=True,
        ).strip()
    if not re.fullmatch("[0-9a-f]{40}", version):
        raise ValueError("Expected a full release SHA.")
    return version


def _model_route() -> ModelRoute:
    route = os.environ.get("SAY_UNCHEESE_MODEL_ROUTE", "ollama")
    if route == "ollama":
        return ollama_route(os.environ.get("SAY_UNCHEESE_LOCAL_MODEL", "granite4:small-h"))
    if route == "requesty":
        model = os.environ.get("SAY_UNCHEESE_HOSTED_MODEL", HOSTED_MODEL) or HOSTED_MODEL
        if len(model) > 200 or not model.isprintable() or " " in model:
            raise ValueError(
                "Set SAY_UNCHEESE_HOSTED_MODEL to one model ID of 1 to 200 printable "
                "characters without spaces."
            )
        _refuse_trial_host(model)
        return requesty_route(model)
    raise ValueError("Set SAY_UNCHEESE_MODEL_ROUTE to ollama or requesty.")


def _refuse_trial_host(model: str) -> None:
    # NVIDIA's own API runs under trial terms that forbid production use.
    if model.lower().startswith("nvidia/"):
        raise ValueError(
            f"{model} is NVIDIA's own API, whose trial terms forbid production use. "
            "Pick a model from services/workshop/hosted_models.py."
        )


def _hosted_fallbacks() -> tuple[str, ...]:
    value = os.environ.get("SAY_UNCHEESE_HOSTED_FALLBACKS", ",".join(HOSTED_FALLBACKS))
    if not value:
        return ()
    models = value.split(",")
    if len(models) > 5 or any(
        not model or len(model) > 200 or not model.isprintable() or " " in model for model in models
    ):
        raise ValueError(
            "Set SAY_UNCHEESE_HOSTED_FALLBACKS to at most 5 comma-separated model IDs. "
            "Use 1 to 200 printable characters per ID without spaces."
        )
    for model in models:
        _refuse_trial_host(model)
    return tuple(models)


@dataclass(frozen=True)
class LiveSettings:
    config: Config
    gateway_cli: Path
    gateway_port: int
    admin: OriginAdmin
    background_host: str
    intake_port: int
    model_proxy_port: int
    build_id: str
    model_route: ModelRoute
    image: str
    helper_count: int
    fallbacks: tuple[str, ...] = ()

    @classmethod
    def from_env(cls) -> Self:
        config = Config.from_env()
        if config.workshops_max != 1:
            raise ValueError("A live worker owns one gateway and one intake port.")
        count = os.environ.get("SAY_UNCHEESE_HELPER_COUNT", "3")
        if count not in ("1", "2", "3"):
            raise ValueError("Set SAY_UNCHEESE_HELPER_COUNT to 1, 2 or 3.")
        background = os.environ.get("SAY_UNCHEESE_BACKGROUND_HOST", "")
        if background == config.picture_host:
            raise ValueError("Use separate background and picture hosts.")
        replace(config, picture_host=background)  # Apply the same public DNS checks.
        token_env = os.environ.get("SAY_UNCHEESE_PICTURE_TOKEN_ENV", "PICTURE_ADMIN_TOKEN")
        route = _model_route()
        if route.auth_env and token_env == route.auth_env:
            raise ValueError("Set SAY_UNCHEESE_PICTURE_TOKEN_ENV to a separate variable.")
        try:
            route_key(route)
        except ProfileError as error:
            raise ValueError(f"{error}: the {route.provider_id} route needs it.") from None
        cli = Path(
            os.environ.get("SAY_UNCHEESE_GATEWAY_CLI", str(default_prefix() / "bin/openshell"))
        )
        # Check explicit paths now. Boot also checks the local default before use.
        if "SAY_UNCHEESE_GATEWAY_CLI" in os.environ or os.environ.get("OPENSHELL_PREFIX"):
            _check_cli(cli)
        port = os.environ.get("SAY_UNCHEESE_MODEL_PROXY_PORT", str(DEFAULT_PROXY_PORT))
        if not re.fullmatch("[0-9]{1,5}", port) or not 0 < int(port) <= 65535:
            raise ValueError("Set SAY_UNCHEESE_MODEL_PROXY_PORT to a port from 1 to 65535.")
        proxy_port = int(port)
        gateway_port = _port(
            os.environ.get("SAY_UNCHEESE_GATEWAY_ENDPOINT", "https://127.0.0.1:17691"),
            "https://127.0.0.1:",
        )
        intake_port = _port(
            os.environ.get("SAY_UNCHEESE_INTAKE_BIND", "127.0.0.1:8091"), "127.0.0.1:"
        )
        for other, setting in (
            (gateway_port, "SAY_UNCHEESE_GATEWAY_ENDPOINT"),
            (intake_port, "SAY_UNCHEESE_INTAKE_BIND"),
        ):
            if proxy_port == other:
                raise ValueError(f"SAY_UNCHEESE_MODEL_PROXY_PORT and {setting} both use {other}.")
        return cls(
            config,
            cli,
            gateway_port,
            OriginAdmin.from_env(token_env=token_env),
            background,
            intake_port,
            proxy_port,
            _build_id(config),
            route,
            os.environ.get("SAY_UNCHEESE_SANDBOX_IMAGE", "say-uncheese-sandbox:live"),
            int(count),
            _hosted_fallbacks() if route.provider_id == "requesty" else (),
        )


class _DeliveryLedger(Ledger):
    """Keep only bytes returned by a committed replacement send."""

    def __init__(self, path, delivered, asset):
        def verify(recipe, staged):
            return verified_replacement(recipe, staged, asset, use_core=True)

        super().__init__(path, verify_release=verify)
        self.delivered = delivered

    def send(self, version_id, fence):
        data = super().send(version_id, fence)
        self.delivered[version_id] = data
        return data


def _deny_policy(boot: bytes, host: str, rows: list) -> bytes:
    """The boot policy plus a deny rule for every withdrawn photo this host can carry.

    A row the rule cannot carry (another host, say) is left out and logged: the boot
    policy grants nothing for it either, and it must not cost the other photos their deny.
    """
    base = yaml.safe_load(boot)
    kept = []
    for row in rows:
        try:
            replacement_policy(base, host, WORKER, [row])
        except ValueError:
            continue
        kept.append(row)
    if len(kept) < len(rows):
        _LOG.warning(
            "Take-back deny rule left out %d withdrawn rule(s) it cannot carry",
            len(rows) - len(kept),
        )
    return replacement_policy(base, host, WORKER, kept)


def model_proxy(settings, record, picture_digests):
    route = settings.model_route
    return ModelProxy(
        route.provider["baseUrl"],
        auth_env=route.auth_env or None,
        primary_model=route.model,
        ollama=route.provider_id == "ollama",
        fallbacks=settings.fallbacks if route.provider_id == "requesty" else (),
        record=record,
        build_id=settings.build_id,
        picture_digests=picture_digests,
    )


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError
    return fields


def _check_ready(proxy, model, digests):
    tool = {
        "name": "ready",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    }
    body = json.dumps(
        {
            "model": model,
            "messages": [{"role": "user", "content": "Call ready once with no arguments."}],
            "tools": [{"type": "function", "function": tool}],
            "stream": False,
        }
    ).encode()
    # Use this room's WSGI app directly. A cold room starts its listener only at grant.
    request = {
        "REQUEST_METHOD": "POST",
        "PATH_INFO": "/chat/completions",
        "CONTENT_TYPE": "application/json",
        "CONTENT_LENGTH": str(len(body)),
        "wsgi.input": BytesIO(body),
    }
    status = None

    def start(line, headers):
        nonlocal status
        status = line.split()[0]

    reply = proxy(request, start, pre_upload_digests=digests)
    data = bytearray()
    try:
        if status != "200":
            return False
        for chunk in reply:
            data.extend(chunk)
            if len(data) > 1_048_576:
                return False
    finally:
        if hasattr(reply, "close"):
            reply.close()
    try:
        result = json.loads(data, object_pairs_hook=_unique_fields)
        match result:
            case {"choices": [{"message": {"tool_calls": [{"function": function} as call]}}]}:
                if call.get("type", "function") != "function":
                    return False
                match function:
                    case {"name": "ready", "arguments": str() as arguments}:
                        return json.loads(arguments, object_pairs_hook=_unique_fields) == {}
    except (ValueError, RecursionError):
        # Parser errors can contain private model output.
        return False
    return False


class LiveEnvironment:
    # OpenShell may answer a delete with DELETION_OUTCOME_ACCEPTED while the
    # gateway record still exists; its proto says to watch until it disappears.
    sandbox_removal_wait = 90.0

    def __init__(self, workshop_id: str, path: Path, settings: LiveSettings):
        self.workshop_id = workshop_id
        self._unused = settings.config.ready_room and workshop_id == ""
        self._booted = False
        self.path = path
        self.settings = settings
        self.host = settings.config.picture_host
        self.admin = settings.admin
        self.root = path.parent
        self.gateway = Gateway(
            port=settings.gateway_port,
            prefix=settings.gateway_cli.parent.parent,
            guard_ledger=path,
            evidence=self.root / "gateway",
        )
        self.gateway.cli = settings.gateway_cli
        self.intake = IntakeApp(self.root / "intake", socket_timeout=30)
        self.server = self.thread = None
        self.proxy_server = self.proxy_thread = None
        self.proxy = model_proxy(
            settings, self.root / "model-requests.jsonl", self._picture_digests
        )
        self.base = self.root / "helper.base.yaml"
        self.core_scene_background = False
        self.boundary = self.root / "no-photo.yaml"
        self.profiles: dict[str, HelperProfile] = {}
        self.session_salt = secrets.token_hex(32)
        self.telegram: OwnerChannel | None = None
        # Helpers whose tool record has not been copied yet. Their folders must outlive cleanup.
        self.unkept_records: dict[str, HelperProfile] = {}
        self.origin_runs: dict[str, str | None] = {}
        self.picture_sizes: dict[str, int] = {}
        self.cuts: defaultdict[str, set[str]] = defaultdict(set)
        self.approver = Approver(
            self.gateway.channel,
            sandbox_workspace="default",
            picture_host=self.host,
            picture_port=443,
            worker_binary=WORKER,
            prover=self.gateway.prefix / "bin/openshell-prover",
            boundary_base=self.boundary,
        )
        self.bindings: dict[str, tuple[str, str]] = {}
        self.warm_turns: dict[str, dict] = {}
        self.greetings: dict[str, str] = {}
        self.attempts: dict[str, Path] = {}
        self.versions: dict[str, list[int]] = {}
        self.failed: set[int] = set()
        self.delivered: dict[int, bytes] = {}

    def _profile(self, helper):
        if helper not in self.profiles:
            self.profiles[helper] = HelperProfile(
                self.gateway,
                self.settings.model_route,
                self.settings.image,
                self.base,
                name=helper,
                proxy_port=self.settings.model_proxy_port,
                session_salt=self.session_salt,
            )
        return self.profiles[helper]

    def open_chat(self, token: str) -> OwnerChannel:
        home = self.gateway.reserve_home()
        state = home.parent
        # A crash can precede the first upload and its teardown record. Record
        # only the gateway name and inode before publishing any bearer.
        marker = self.root / f"chat-{state.name}.{state.stat().st_ino}"
        marker.touch(mode=0o600, exist_ok=False)
        for number in range(1, self.settings.helper_count + 1):
            profile = self._profile(f"helper-{number}")
            write_session(profile.directory(home), self.workshop_id, token)
        self.telegram = OwnerChannel(self.profiles["helper-1"])
        return self.telegram

    def owner_model_check(self) -> dict:
        model = self.settings.model_route.model
        start = time.monotonic()
        try:
            passed = _check_ready(self.proxy, model, self._picture_digests(pre_upload=True))
        except Exception:
            # Never log upstream bodies, parser errors or request headers.
            passed = False
        elapsed = round((time.monotonic() - start) * 1000)
        return {"passed": passed, "model": model, "elapsed_ms": elapsed}

    def owner_ready(self) -> tuple[bool, str]:
        routes = os.environ.get("SAY_UNCHEESE_OWNER_ROUTES", "ollama")
        allowed = {r.strip() for r in routes.split(",") if r.strip()}
        if self.settings.model_route.provider_id not in allowed:
            return False, "route"

        # The general clean_record check permits other builds and upstream errors.
        # Read this room's complete record under the same lock as the proxy writer.
        def open_record(path, flags):
            return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)

        seen_chat = False
        try:
            with (
                self.proxy.lock,
                open(self.proxy.record, encoding="utf-8", opener=open_record) as lines,
            ):
                info = os.fstat(lines.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    return False, "record_shared"
                for line in lines:
                    row = json.loads(line, object_pairs_hook=_unique_fields)
                    if (
                        not isinstance(row, dict)
                        or row.get("build_id") != self.settings.build_id
                        or row.get("verdict") != "pass"
                    ):
                        return False, "record_failed"
                    if row.get("method") == "POST" and row.get("path") == "/chat/completions":
                        seen_chat = True
        except (OSError, ValueError, RecursionError):
            return False, "record_missing"
        if not seen_chat:
            return False, "no_chat"
        return True, ""

    def adopt(self, workshop_id: str) -> None:
        self._unused = False
        self.workshop_id = workshop_id

    def stop_turns(self) -> None:
        """Ask each helper's running turn to end, so its thread returns and teardown can run."""
        for profile in list(self.profiles.values()):
            profile.stop_turn()

    def healthy(self) -> bool:
        try:
            gw = self.gateway
            if not self._booted or gw.proc.poll() is not None or not gw.guard_alive():
                return False
            names = self._listed(timeout=1.0, ready=True)
            return names is not None and all(box in names for box, _ in self.bindings.values())
        except Exception:
            return False

    def _picture_digests(self, *, pre_upload=False) -> set[str]:
        # The fixed owner check and unused room warm-up both precede grant.
        uri = self.path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            digests = {row[0] for row in db.execute("SELECT asset FROM current_consent")}
        if not digests and (pre_upload or (self._unused and not self._booted)):
            return set()
        if not digests or any(not re.fullmatch("[0-9a-f]{64}", d) for d in digests):
            raise ValueError("Missing or invalid workshop picture digest.")
        return digests

    def _core_scene_policy(self) -> bytes | None:
        # Check the same descriptor we read. A pipe must never block room boot.
        try:
            fd = os.open(self.root / "core-scene.yaml", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        except OSError:
            raise ValueError(_INVALID_SCENE) from None
        try:
            info = os.fstat(fd)
            host = self.settings.background_host
            if (
                not host
                or not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
            ):
                raise ValueError(_INVALID_SCENE)
            with TemporaryDirectory(dir=self.root) as folder:
                out = Path(folder) / "expected.yaml"
                expected = control_policy(_POLICY / "helper.base.yaml", host, out).read_bytes()
            if info.st_size != len(expected) or os.read(fd, len(expected) + 1) != expected:
                raise ValueError(_INVALID_SCENE)
            return expected
        except (OSError, PolicyError):
            raise ValueError(_INVALID_SCENE) from None
        finally:
            os.close(fd)

    def _policies(self):
        scene = self._core_scene_policy()
        for source, destination in (
            ("helper.base.yaml", self.base),
            ("boundary/no-photo.yaml", self.boundary),
        ):
            policy = yaml.safe_load((_POLICY / source).read_text())
            rules = policy["network_policies"]
            if destination == self.base and scene is not None:
                if rules["card_intake"]["endpoints"][0]["port"] != self.settings.intake_port:
                    raise ValueError(_INVALID_SCENE)
                # Boot and withdrawal use our copy, never the room's request file.
                destination.write_bytes(scene)
                continue
            rules["card_intake"]["endpoints"][0]["port"] = self.settings.intake_port
            if destination == self.boundary:
                rules["backgrounds"]["endpoints"][0]["host"] = self.settings.background_host
            destination.write_text(yaml.safe_dump(policy, sort_keys=False))
        self.core_scene_background = scene is not None

    def _scene_background_done(self) -> bool:
        return background_done(self.root / SCENE_BACKGROUND_DONE)

    def _counters(self, origin_id):
        """Read the origin. Remember its run from the first read, before any card asks."""
        report = self.admin.counters(origin_id)
        self.origin_runs.setdefault(origin_id, report.get("run"))
        return report

    def _runner(self, helper, ledger, decide):
        return HelperRunner(
            self.profiles[helper],
            self.gateway,
            self.intake,
            ledger,
            self.approver,
            self._counters,
            self.host,
            self.root / "attempts",
            decide,
            model_proxy=self.proxy,
            warm_turn=self.warm_turns.get(helper, {}),
        )

    def _start_listeners(self):
        self.server = make_server(
            "127.0.0.1", self.settings.intake_port, self.intake, _ThreadedServer, _QuietHandler
        )
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        port = self.settings.model_proxy_port
        try:
            self.proxy_server = make_server(
                "127.0.0.1", port, self.proxy, proxy._ThreadedServer, proxy._QuietHandler
            )
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                raise OSError(
                    exc.errno, f"SAY_UNCHEESE_MODEL_PROXY_PORT {port} is already in use."
                ) from exc
            raise
        self.proxy_thread = Thread(target=self.proxy_server.serve_forever, daemon=True)
        self.proxy_thread.start()

    def _host_refused(self, attempt):
        """Only use the last request from this warm turn. Old rows have no tries."""
        try:
            with (attempt.path / "model-requests.jsonl").open("rb") as log:
                last = deque(log, maxlen=1)
            if not last:
                return False
            tries = json.loads(last[0]).get("tries", [])
            return bool(tries) and all(
                t["status"] is None or not 200 <= t["status"] < 300 for t in tries
            )
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            return False

    def _ask_greeting(self, runner, session, attempt, template):
        """Let the helper write the line on one card design. Nothing here may stop a start."""
        saved = {"template": template, "line": None, "fix": None}
        try:
            line = runner.greet(session, attempt, template)
            if line is not None:
                if len(line) >= 2 and line[0] == line[-1] == '"':
                    line = line[1:-1].strip()
                saved |= {"line": line, "fix": check(line)}
                if saved["fix"] is None:
                    self.greetings[template] = line
        except Exception as exc:  # noqa: BLE001 - the card has a fixed line too
            saved["error"] = type(exc).__name__
        with suppress(OSError):
            attempt.save("greeting.json", saved)

    def _warm(self, helper, template, failures):
        step = "ledger"
        attempt = None
        try:
            with closing(Ledger(self.path)) as ledger:
                step = f"profile {helper}"
                self._profile(helper).build()
                runner = self._runner(helper, ledger, None)
                attempt = Attempt(runner.evidence_root, helper)
                step = f"warm {helper}"
                if failures:
                    raise GatewayError("Another helper did not start.")
                session = f"agent:main:{helper}"
                warm = runner.warm(session, attempt)
                if self._unused and not failures:
                    self._ask_greeting(runner, session, attempt, template)
                return warm
        except Exception:
            if attempt is not None and self._host_refused(attempt):
                step += " model host refused"
            failures[helper] = step
            # A workshop needs every helper. Never wait minutes for a turn that cannot help.
            self.stop_turns()
            raise

    def _warm_helpers(self):
        count = self.settings.helper_count
        helpers = [f"helper-{i}" for i in range(1, count + 1)]
        failures = {}
        with ThreadPoolExecutor(max_workers=count) as pool:
            turns = {
                h: pool.submit(self._warm, h, CARDS[i], failures) for i, h in enumerate(helpers)
            }
            # A turn clears its stop when it begins, so a stop sent just before then is
            # lost. Once a start has failed, ask again each second until every start ends.
            pending = set(turns.values())
            while pending:
                _, pending = wait(
                    pending, timeout=1.0 if failures else None, return_when=FIRST_COMPLETED
                )
                if failures:
                    self.stop_turns()

        # Each warm turn registers its sandbox. Keep one delete per name.
        boxes = self.gateway.sandboxes
        boxes[:] = dict.fromkeys(boxes)
        first = None
        for helper, turn in turns.items():
            try:
                box, node, warm = turn.result()
                if any(box == s or node == n for s, n in self.bindings.values()):
                    error = GatewayError("Warm sessions share a sandbox.")
                    error.boot_step = f"warm {helper}"
                    raise error
            except BaseException as exc:
                first = first or exc
                continue
            self.bindings[helper] = (box, node)
            self.warm_turns[helper] = warm
            self.versions[helper] = []
        if failures:
            # The first one that failed. The others may have been stopped because of it.
            helper = next(iter(failures))
            error = turns[helper].exception()
            error.boot_step = failures[helper]
            raise error
        if first is not None:
            raise first

    def boot(self) -> list[str]:
        if self._booted:
            if not self.core_scene_background and self._core_scene_policy() is not None:
                raise ValueError(_INVALID_SCENE)
            return list(self.bindings)
        step = "openshell cli"
        try:
            _check_cli(self.gateway.cli)
            step = "model key"
            route_key(self.settings.model_route)  # Refuse a missing hosted key before any start.
            step = "policies"
            self._policies()
            step = "gateway start"
            self.gateway.start()
        except Exception as exc:
            exc.boot_step = step
            raise
        try:
            step = "listeners"
            self._start_listeners()
            step = "helpers"
            self._warm_helpers()
            self._booted = True
            return list(self.bindings)
        except BaseException as exc:
            if isinstance(exc, Exception) and not hasattr(exc, "boot_step"):
                exc.boot_step = step
            if self.bindings:
                # Keep the gateway and bound helpers available for withdrawal.
                for error in self._stop_listeners():
                    exc.add_note(error)
                if isinstance(exc, Exception):
                    raise PartialBoot(list(self.bindings)) from exc
            else:
                try:
                    self.teardown()
                except GatewayError as cleanup:
                    exc.add_note(str(cleanup))
                except BaseException as cleanup:
                    exc.add_note(f"Workshop cleanup failed ({type(cleanup).__name__})")
            raise

    def make_card(
        self, job: CardRequest, on_request: Callable[[AccessRequest], Decision]
    ) -> CardOutcome:
        def decide(draft):
            return on_request(
                AccessRequest(
                    secrets.token_urlsafe(18),
                    job.helper,
                    "GET",
                    self.host,
                    draft.path,
                    WORKER,
                    draft.shown_sha256,
                )
            )

        card = CardJob(
            f"card-{job.version}",
            job.helper,
            f"agent:main:{job.helper}",
            job.origin_id,
            job.asset_sha256,
            job.template,
        )
        self.versions[job.helper].append(job.version)
        fetched = False
        stamp = secrets.token_hex(12)
        attempt = self.root / "attempts" / f"{stamp}-{card.job_id}"
        self.attempts[job.helper] = attempt
        try:
            with closing(Ledger(self.path)) as ledger:
                result = self._runner(job.helper, ledger, decide).make_card(
                    card, stamp=stamp, prepared=(job.version, *self.bindings[job.helper])
                )
            fetched = origin_requests(result.origin, [job.helper]) > result.requests_before
            if fetched and result.picture_allow_lines and not result.errors:
                data = Path(result.cards[-1]["path"]).read_bytes()
                if sha256(data).hexdigest() == result.card_sha256:
                    return CardOutcome(data, True, None, result.attempt)
        except Exception:
            # Keep partial evidence local. The service can still withdraw failed jobs.
            pass
        self.failed.add(job.version)
        return CardOutcome(None, fetched, "card_failed", str(attempt))

    def render_plain(self, template: str) -> bytes:
        return render(approved_recipe(template))

    def take_back(
        self,
        asset_id: str,
        origin_id: str,
        helpers: list[str],
        on_event: Callable[[dict], None] | None = None,
    ) -> TakeBackOutcome:
        if not ORIGIN_ID.fullmatch(origin_id):
            raise ValueError("Invalid origin id.")
        if sorted(helpers) != sorted(self.bindings):
            raise ValueError("Withdrawal must cover every bound helper.")
        picture = PictureApp(self.settings.config.origin_root)._path(origin_id)
        with suppress(FileNotFoundError):  # A repeat can follow a completed purge.
            self.picture_sizes[origin_id] = picture.stat().st_size
        replacement = self.root / "takeback" / "withdrawn.yaml"
        bindings = [HelperBinding(h, self.bindings[h][0], replacement) for h in helpers]
        gw = self.gateway
        policies = GatewayPolicies(gw)
        by_sandbox = {binding.sandbox: binding for binding in bindings}
        rule = dict(host=self.host, port=443, method="GET", path="/p/" + origin_id)
        with closing(_DeliveryLedger(self.path, self.delivered, asset_id)) as ledger:
            rebuilt = False
            # The real build runs after the commit, under the take-back lock. Refuse here,
            # before anything is committed, a boot policy or a new rule that build would
            # refuse. Earlier rows are not checked here: one the deny rule cannot carry is
            # left out after the commit, and must never block a new take-back. The boot
            # policy is read once, here: after the commit nothing depends on that file.
            boot = self.base.read_bytes()
            replacement_policy(yaml.safe_load(boot), self.host, WORKER, [rule])

            def prepare_policy():
                try:
                    data = _deny_policy(boot, self.host, ledger.list_withdrawn())
                except Exception as exc:  # noqa: BLE001 - the boot policy below still cuts
                    # The withdrawal is committed. The deny rule is an extra layer; the
                    # boot policy has no picture endpoint, so it still cuts every helper.
                    _LOG.warning(
                        "Take-back deny rule not built (%s); pushing the boot policy",
                        type(exc).__name__,
                    )
                    data = boot
                _write_private(replacement, data)

            def states(helper):
                nonlocal rebuilt
                if not rebuilt:
                    # TakeBack keeps the revision returned by this withdrawal.
                    rebuild_after(ledger, asset_id, broker.revision, use_core=True)
                    for item in read_rebuilds(ledger, asset_id, broker.revision, self.delivered):
                        if item.card_bytes:
                            facts.replacements[item.replaces] = item.version
                    rebuilt = True
                return {v: ledger.release_state(v) for v in self.versions[helper]}

            facts = LiveFacts(
                policies,
                self.admin,
                origin_id,
                self.host,
                self.picture_sizes.get(origin_id, 0),
                self.attempts,
                states,
                lambda: ledger.revision,
                withdrawal_revision=lambda: broker.revision,
                origin_runs=self.origin_runs,
                cuts=self.cuts[origin_id],
                failed=self.failed,
                stop_turn=lambda helper: self.profiles[helper].stop_turn(),
                core_scene_background=self.core_scene_background,
                scene_background_done=self._scene_background_done,
                ensure_plan=self._replay_plan,
            )
            quarantine = settle.for_gateway(
                gw,
                policies,
                _grants,
                gw.state / "gateway.log",
                before_repush=lambda box, late: facts.before_push(
                    by_sandbox[box], repush=True, late=late
                ),
            )
            broker = TakeBack(
                self.workshop_id,
                ledger,
                _ToldPicture(self.admin, self.profiles, lambda: broker.revision),
                policies,
                facts,
                gw.guard_alive,
                self.root / "takeback",
                quarantine,
                on_event=on_event,
            )
            report = broker.run(asset_id, origin_id, rule, bindings, prepare_policy=prepare_policy)
            return TakeBackOutcome.from_report(report)

    def _replay_plan(self, helper: str, job: dict) -> None:
        """Give a card the take-back stopped early the plan it would have got.

        The take-back can stop a card before the intake holds its plan. The fetch that proves
        the denial replays that card's job, and without a plan the worker sends no request
        that OpenShell could deny. This is the same plan: the same job, helper, picture and
        design, bound to the same sandbox. A plan the intake already holds stays as it is.
        """
        if job["helper_id"] != helper:
            raise ValueError("Wrong picture job")
        if not self.intake.holds(job["job_id"]):
            node = self.bindings[helper][1]
            self.intake.register(
                job["job_id"], helper, job["picture_path"], [job["recipe_id"]], node
            )

    def rebuild(self, asset_id: str, withdrawal_revision: int) -> list[RebuildOutcome]:
        with closing(Ledger(self.path)) as ledger:
            return read_rebuilds(ledger, asset_id, withdrawal_revision, self.delivered)

    @staticmethod
    def _stop_listener(server, thread):
        if server is None:
            return
        try:
            if thread and thread.is_alive():
                server.shutdown()
        finally:
            try:
                server.server_close()
            finally:
                if thread and thread.is_alive():
                    thread.join(timeout=10)
                    if thread.is_alive():
                        raise GatewayError("Listener did not stop.")

    def _listed(self, timeout=30.0, ready=False):
        """The sandboxes this room's gateway holds, or None when it did not send them all.

        A stopped or broken sandbox stays on the list. Set `ready` to leave it out.
        """
        query = api.ListSandboxesRequest()
        query.workspace_scope.workspace = "default"
        with self.gateway.channel() as channel:
            page = rpc.OpenShellStub(channel).ListSandboxes(query, timeout=timeout)
        if page.next_page_token:
            return None
        return [
            s.metadata.name
            for s in page.sandboxes
            if not ready or s.status.phase == api.SANDBOX_PHASE_READY
        ]

    def _sandbox_gone(self, name, timeout=30.0):
        # A delete can succeed before its reply times out. Check the gateway,
        # since the OpenClaw registry can still name an old sandbox.
        names = self._listed(timeout)
        return names is not None and name not in names

    def _wait_sandbox_gone(self, name):
        # Every check and pause is capped by the time left, so the wait ends
        # within the bound even when the gateway answers slowly.
        deadline = time.monotonic() + self.sandbox_removal_wait

        def left():
            return deadline - time.monotonic()

        while not self._sandbox_gone(name, timeout=max(1.0, min(30.0, left()))):
            left_now = left()
            if left_now <= 0:
                return False
            time.sleep(min(1.0, left_now))
        return True

    def _check_gateway_lock(self):
        # A restarted worker has no process handles. Keep the room reserved
        # while a previous gateway still holds the ledger's inherited lock.
        lock = self.path.with_name("gateway.lock")
        if lock.exists():
            with lock.open("rb") as probe:
                try:
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise GatewayError("Previous gateway is still running.") from None

    def _stop_listeners(self) -> list[str]:
        errors = []
        try:
            self._stop_listener(self.server, self.thread)
            self.server = None
        except BaseException as exc:
            errors.append(f"intake shutdown ({type(exc).__name__})")
        try:
            self._stop_listener(self.proxy_server, self.proxy_thread)
            self.proxy_server = None
        except BaseException as exc:
            errors.append(f"model proxy shutdown ({type(exc).__name__})")
        return errors

    def _keep_tool_record(self, helper, profile):
        # The gateway deletes the profile folder, so copy the plugin's record first.
        # A cleanup that has to run again copies it again.
        try:
            rows = (profile.dir / "tool-calls.jsonl").read_bytes()
        except FileNotFoundError:
            return  # The helper never asked for a tool.
        folder = self.root / "tool-calls"
        folder.mkdir(mode=0o700, exist_ok=True)
        # Replace in one step, so a copy that fails halfway never spoils an earlier one.
        part = folder / f".{helper}.jsonl.part"
        try:
            fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                kept = os.fdopen(fd, "wb")
            except BaseException:
                os.close(fd)
                raise
            with kept:
                kept.write(rows)
            os.replace(part, folder / f"{helper}.jsonl")
        finally:
            part.unlink(missing_ok=True)

    def teardown(self) -> dict:
        if self.telegram is not None and not self.telegram.closed:
            self.telegram.close()
        errors = self._stop_listeners()
        removed = []
        settings = []

        @contextmanager
        def attempt(step):
            try:
                yield
            except Exception as exc:
                errors.append(f"{step} ({type(exc).__name__})")

        gw = self.gateway
        # Copy each helper's tool record first: a gateway that ended makes cleanup forget
        # the profiles, but their folders are still on this host. A record that cannot be
        # copied stays listed for the next cleanup, and its folder is kept until then.
        for helper, profile in {**self.unkept_records, **self.profiles}.items():
            if profile.dir is not None:
                self.unkept_records[helper] = profile
                with attempt(f"tool record {helper}"):
                    self._keep_tool_record(helper, profile)
                    del self.unkept_records[helper]
        orphans = gw.state is None or gw.proc is None or gw.proc.poll() is not None
        if orphans:
            # A gateway that ended cannot list or delete its sandboxes. Docker still can.
            self.profiles.clear()
            gw.sandboxes.clear()
        if gw.state is not None:
            for helper, profile in list(self.profiles.items()):
                if profile.dir is None:
                    del self.profiles[helper]
                    continue
                with attempt("sandbox discovery"):
                    # Even a failed warm turn can have created a sandbox.
                    try:
                        names = [name for group in profile.sandboxes().values() for name in group]
                    except Exception:
                        # The host runs one room at a time, so a helper's list that never
                        # answers must not hold it. The gateway knows every sandbox it started.
                        names = self._listed()
                        if names is None:
                            raise GatewayError("Incomplete sandbox list") from None
                    for name in names:
                        if name not in gw.sandboxes:
                            gw.sandboxes.append(name)
                    # Keep only failed discoveries. Registries can retain deleted names.
                    del self.profiles[helper]
            for name in gw.sandboxes.copy():
                start = len(errors)
                with attempt(f"sandbox delete {name}"):
                    gw.run("sandbox", "delete", name, timeout=60)
                with attempt(f"sandbox verify {name}"):
                    if not self._wait_sandbox_gone(name):
                        raise GatewayError("Sandbox removal unconfirmed")
                    # A lost reply is harmless only after the gateway confirms removal.
                    del errors[start:]
                    gw.sandboxes.remove(name)
                    removed.append(name)
            # stop() erases the gateway registration and TLS files needed for retries, and
            # the profile folders that hold any tool record not yet copied.
            if not gw.sandboxes and not self.profiles and not self.unkept_records:
                with attempt("gateway stop"):
                    report = gw.stop()
                    errors.extend(f"gateway stop ({error})" for error in report["errors"])
                    settings = report["settings_deleted"]
        with attempt("gateway lock"):
            self._check_gateway_lock()
            # The lock file shows that this room had a gateway. None holds it any more, and
            # this host runs one room at a time.
            if orphans and self.path.with_name("gateway.lock").exists():
                removed.extend(remove_sandbox_containers())
        if not errors and self.intake.root.exists():
            with attempt("intake removal"):
                shutil.rmtree(self.intake.root)
        if errors:
            raise GatewayError(", ".join(errors))
        return dict(sandboxes_deleted=removed, settings_deleted=settings)
