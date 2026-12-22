"""Build one OpenClaw helper profile bound to one OpenShell gateway (plan task LP09).

Each workshop gets its own OpenShell gateway (services.broker.gateway) and, inside that
gateway's private HOME, one OpenClaw profile per helper. OpenClaw, the OpenShell CLI it calls
and the SSH proxy it opens therefore all see the same gateway registration, and nothing
is shared with another workshop.

What the profile enforces (checked by tests/broker/test_openclaw_profile.py and, against
a real OpenClaw, by tests/live/test_sandbox_explain.py):
- every session is sandboxed (`mode: all`) on the OpenShell backend, one sandbox per
  session (`scope: session`), created with `autoProviders: false` and the no-network
  base policy;
- inside the sandbox only exec, read, write and ls exist;
- web, media, UI, nodes, automation, messaging, memory, agent, session and plugin tool
  groups, secrets, code execution and the GitHub plugin are denied, and elevated exec
  is off, so no tool can reach the picture from the host (trap D26).

The template is parsed as JSON first and placeholders are replaced only where a whole
string value equals `${NAME}`, so a value can never inject configuration.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import sqlite3
import stat
import subprocess
import tempfile
import time
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event

from services.broker import gateway
from services.broker.gateway import Gateway, child_env

REPO = Path(__file__).resolve().parents[2]
TEMPLATE = REPO / "openclaw/profile/config.json5.tmpl"
AGENTS_MD = REPO / "openclaw/profile/AGENTS.md"
SKILLS = REPO / "openclaw/skills"
PLUGIN = REPO / "openclaw/plugin"
PLUGIN_FILES = (
    "package.json",
    "openclaw.plugin.json",
    "index.js",
    "hooks.js",
    "files.js",
    "command.js",
)
STATE_MAX = 1 << 20  # Same byte limit as the plugin's reader.
OPENCLAW = Path(os.environ.get("OPENCLAW_BIN", Path.home() / ".local/opt/openclaw/bin/openclaw"))
EXTENSIONS = Path(
    os.environ.get("SAY_UNCHEESE_OPENCLAW_EXTENSIONS", Path.home() / ".openclaw-r2/extensions")
)
DEFAULT_PROXY_PORT = 8093  # 8092 belongs to the background origin (deploy/systemd).
# No process tool: with it, OpenClaw hands a running command back after 10 seconds, and a
# helper can lose the answer. Without it, exec returns when the command ends.
SANDBOX_TOOLS = ("exec", "read", "write", "ls")
OFF_PLUGINS = ("browser", "canvas", "github")
# Bounds for reading an agent transcript as evidence (its tool output is sandbox data).
TRANSCRIPT_EVENT_MAX = 1 << 20  # UTF-8 bytes kept per event
TRANSCRIPT_EVENTS_MAX = 5000  # events kept per session
TRANSCRIPT_PACKED_MAX = 8 << 20  # compressed bytes loaded per event
TRANSCRIPT_TEXT_MAX = 8 << 20  # text bytes loaded per event (the head is kept)
TRANSCRIPT_SESSION_MAX = 64 << 20  # UTF-8 bytes kept per session


def _utf8_prefix(data: bytes, limit: int) -> bytes:
    """The longest prefix of at most `limit` bytes that does not end inside a character."""
    cut = data[:limit]
    if len(cut) == len(data):
        return cut
    end = len(cut)
    back = 0
    while back < 3 and end - back > 0 and (cut[end - back - 1] & 0xC0) == 0x80:
        back += 1
    if end - back > 0:
        lead = cut[end - back - 1]
        need = (
            2
            if lead >> 5 == 0b110
            else 3
            if lead >> 4 == 0b1110
            else 4
            if lead >> 3 == 0b11110
            else 1
        )
        if need > back + 1:
            return cut[: end - back - 1]
    return cut


def _kept_text(data: bytes, cut: bool) -> tuple[str, bool]:
    """Decode kept bytes so the text re-encodes to at most TRANSCRIPT_EVENT_MAX bytes."""
    if cut:
        data = _utf8_prefix(data, TRANSCRIPT_EVENT_MAX)
    text = data.decode("utf-8", "replace")
    encoded = text.encode("utf-8")
    if len(encoded) > TRANSCRIPT_EVENT_MAX:
        # Replacement characters can grow invalid bytes; trim the valid text again.
        text = _utf8_prefix(encoded, TRANSCRIPT_EVENT_MAX).decode("utf-8")
        cut = True
    return text, cut


def _unpack_capped(packed: bytes) -> tuple[bytes, bool] | None:
    """Decompress one zstd event, reading at most TRANSCRIPT_EVENT_MAX + 1 bytes of output.

    Returns (bytes read, cut) where cut says the event was longer than the cap, or None
    when zstd cannot unpack it. A cut result keeps its extra byte so the caller can trim
    to a character boundary.
    """
    with tempfile.NamedTemporaryFile() as src:
        src.write(packed)
        src.flush()
        with subprocess.Popen(
            ["zstd", "-dcq", src.name],
            env=child_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as proc:
            out = proc.stdout.read(TRANSCRIPT_EVENT_MAX + 1)
            cut = len(out) > TRANSCRIPT_EVENT_MAX
            if cut:
                proc.kill()
            elif proc.wait(timeout=30) != 0:
                return None
    return out, cut


def _load_value(con: sqlite3.Connection, column: str, cap: int, rowid: int) -> bytes | None:
    """One transcript value as bytes, or None when the row is gone or the value is over cap.

    octet_length() reads the stored size without loading the value, for TEXT and BLOB.
    """
    if column not in ("event_json", "event_zstd"):
        raise ValueError(column)
    got = con.execute(
        f"SELECT CASE WHEN octet_length({column}) <= ? THEN CAST({column} AS BLOB) END "
        "FROM transcript_events WHERE rowid = ?",
        (cap, rowid),
    ).fetchone()
    return None if got is None or got[0] is None else bytes(got[0])


DENIED = (
    "group:web",
    "group:media",
    "group:ui",
    "group:nodes",
    "group:automation",
    "group:messaging",
    "group:memory",
    "group:agents",
    "group:sessions",
    "group:plugins",
    "process",
    "secrets",
    "code_execution",
    "edit",
    "apply_patch",
    "tool_search",
    "tool_describe",
    "dispatch_action",
    "view_image",
)
PLACEHOLDERS = ("MODEL_ID", "OPENSHELL_WRAPPER", "GATEWAY_NAME", "SANDBOX_IMAGE", "BASE_POLICY")


class ProfileError(RuntimeError):
    @classmethod
    def from_cli(cls, command, out):
        message = f"{command} failed (exit {out.returncode})"
        detail = out.stderr.strip()[-400:]
        if not detail:
            try:
                data = json.loads(out.stdout)
            except ValueError:
                data = None
            match data:
                case {"ok": False, "error": {"type": "cli_error", "message": str(reason)}}:
                    detail = reason[-400:]
        return cls(f"{message}: {detail}" if detail else message)


class TurnStopped(ProfileError):
    """The host ended a turn that went on after its picture was taken back."""


# How long a stopped turn may take to end by itself, and then to close its output.
STOP_GRACE = 5.0


def _run_turn(args, *, stop, timeout, **kwargs) -> subprocess.CompletedProcess:
    """Like subprocess.run, but end the turn's process group once `stop` is set.

    Only this thread signals and reaps the process. A turn that finished first stands.
    """
    if stop.is_set():
        raise TurnStopped("the host stopped this turn after the take-back")
    deadline = time.monotonic() + timeout
    pipe = subprocess.PIPE
    process = subprocess.Popen(args, stdout=pipe, stderr=pipe, start_new_session=True, **kwargs)
    grace = 0.0
    try:
        while True:
            try:
                left = max(0.0, deadline - time.monotonic())
                streams = process.communicate(timeout=min(0.25, left))
                break
            except subprocess.TimeoutExpired:
                # Partial output is unscrubbed, so neither error carries it.
                if stop.is_set():
                    grace = STOP_GRACE
                    raise TurnStopped("the host stopped this turn after the take-back") from None
                if not left:
                    raise subprocess.TimeoutExpired(args, timeout) from None
    except BaseException:
        _end_group(process, grace)
        raise
    stdout, stderr = (data.decode(errors="replace") for data in streams)
    return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)


def _end_group(process, grace) -> None:
    """End the group while its leader is unreaped, so its id cannot belong to anyone else."""
    if process.returncode is None:
        if grace:
            _signal_group(process, signal.SIGTERM)
            end = time.monotonic() + grace
            while time.monotonic() < end and not _exited(process):
                time.sleep(0.05)
        _signal_group(process, signal.SIGKILL)
        # A child that left the group can hold the output open. Never wait for it.
        with suppress(subprocess.TimeoutExpired):
            process.communicate(timeout=STOP_GRACE)
    process.stdout.close()
    process.stderr.close()
    with suppress(subprocess.TimeoutExpired):
        process.wait(timeout=1)


def _signal_group(process, number) -> None:
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, number)


def _exited(process) -> bool:
    """Look without reaping. macOS has no waitid() here, so it waits the whole grace."""
    if not hasattr(os, "waitid"):
        return False
    return os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None


@dataclass(frozen=True)
class ModelRoute:
    """One model provider block. It never carries a secret: keys come from the
    environment or OpenShell providers, never from the profile file."""

    provider_id: str
    model: str
    provider: dict
    auth_env: str = ""

    @property
    def model_id(self) -> str:
        return f"{self.provider_id}/{self.model}"


def ollama_route(model: str = "granite4:small-h", base_url: str = "http://127.0.0.1:11434"):
    return ModelRoute(
        "ollama",
        model,
        {
            "baseUrl": base_url,
            "api": "ollama",
            "timeoutSeconds": 300,
            "models": [{"id": model, "name": model, "params": {"keep_alive": "15m"}}],
        },
    )


def requesty_route(model: str, base_url: str = "https://router.requesty.ai/v1") -> ModelRoute:
    return ModelRoute(
        "requesty",
        model,
        {
            "baseUrl": base_url,
            "api": "openai-completions",
            "apiKey": "host-model-proxy",
            "timeoutSeconds": 300,
            "models": [{"id": model, "name": model}],
        },
        auth_env="REQUESTY_API_KEY",
    )


def install_plugin(extensions: Path) -> None:
    plugin = extensions / "say-uncheese"
    plugin.mkdir(parents=True)
    for name in PLUGIN_FILES:
        shutil.copyfile(PLUGIN / name, plugin / name)


def _plugin_paths(directory: Path) -> dict[str, str]:
    return {
        "state_file": str(directory / "withdrawn.json"),
        "record_file": str(directory / "tool-calls.jsonl"),
        "session_file": str(directory / "session.json"),
    }


_SESSION_PART = ".session.json.part"


def write_session(directory: Path, workshop_id: str, token: str) -> None:
    """Publish only the workshop bearer, outside the helper's workspace."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", workshop_id) or not re.fullmatch(
        r"[A-Za-z0-9_-]+", token
    ):
        raise ProfileError("Invalid workshop session.")
    path = Path(_plugin_paths(directory)["session_file"])
    data = dict(api="http://127.0.0.1:8080", workshop_id=workshop_id, token=token)
    part = directory / _SESSION_PART
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w") as tmp:
            os.fchmod(fd, 0o600)
            json.dump(data, tmp)
            tmp.flush()
            os.fsync(fd)
        os.replace(part, path)
    finally:
        part.unlink(missing_ok=True)


def remove_sessions(marker: Path) -> None:
    """Use only a recorded private gateway directory, never a path from a session."""
    match = re.fullmatch(r"chat-(su\.[a-z0-9_]+)\.(\d+)", marker.name)
    if not match or marker.parent.is_symlink() or marker.is_symlink():
        raise ValueError("Invalid chat recovery marker.")
    state = gateway.STATE_ROOT / match[1]
    try:
        info = state.lstat()
    except FileNotFoundError:
        pass  # The gateway already stopped and removed its home.
    else:
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or info.st_ino != int(match[2])
        ):
            raise ValueError("Expected the original private gateway directory.")
        home = state / "home"
        if home.is_symlink():
            raise ValueError("Unexpected gateway home link.")
        for number in range(1, 4):
            directory = home / f".openclaw-helper-{number}"
            if directory.is_symlink():
                raise ValueError("Unexpected profile link.")
            Path(_plugin_paths(directory)["session_file"]).unlink(missing_ok=True)
            (directory / _SESSION_PART).unlink(missing_ok=True)
    marker.unlink(missing_ok=True)


def render(values: dict[str, str]) -> dict:
    """Parse the template, then replace whole-string `${NAME}` values."""
    missing = [k for k in PLACEHOLDERS if k not in values]
    if missing:
        raise ProfileError(f"missing template values: {', '.join(missing)}")
    extra = sorted(set(values) - set(PLACEHOLDERS))
    if extra:
        raise ProfileError(f"unknown template values: {', '.join(extra)}")
    paths = _plugin_paths(Path(values["OPENSHELL_WRAPPER"]).parent)
    values = values | {key.upper(): path for key, path in paths.items()}

    def fill(node):
        if isinstance(node, dict):
            return {k: fill(v) for k, v in node.items()}
        if isinstance(node, list):
            return [fill(v) for v in node]
        if isinstance(node, str) and "${" in node:
            name = node[2:-1] if node.startswith("${") and node.endswith("}") else None
            if name not in values:
                raise ProfileError(f"template placeholder not filled: {node}")
            value = values[name]
            if not isinstance(value, str) or not value:
                raise ProfileError(f"template value {name} must be a nonempty string")
            return value
        return node

    return fill(json.loads(TEMPLATE.read_text()))


def check(cfg: dict) -> None:
    """Refuse a profile that does not hold the isolation this product depends on."""
    sb = cfg["agents"]["defaults"]["sandbox"]
    if (sb.get("mode"), sb.get("backend"), sb.get("scope")) != ("all", "openshell", "session"):
        raise ProfileError("every session must be sandboxed on OpenShell, one per session")
    tools = cfg["tools"]
    if tuple(tools["sandbox"]["tools"]["allow"]) != SANDBOX_TOOLS:
        raise ProfileError(f"sandbox tools must be exactly {', '.join(SANDBOX_TOOLS)}")
    absent = [d for d in DENIED if d not in tools.get("deny", [])]
    if absent:
        raise ProfileError(f"tool denies missing: {', '.join(absent)}")
    if tools.get("elevated", {}).get("enabled") is not False:
        raise ProfileError("elevated exec must be off")
    # Tool Search adds dispatcher tools and keeps web_fetch and memory tools
    # direct for local Ollama models, so the offered list must be exactly the
    # sandbox tools with no search surface.
    if tools.get("toolSearch") is not False:
        raise ProfileError("toolSearch must be false")
    plugins = cfg.get("plugins") or {}
    entries = plugins.get("entries") or {}
    if not entries.get("say-uncheese"):
        raise ProfileError("missing say-uncheese plugin")
    shell = entries["openshell"]["config"]
    if shell.get("autoProviders") is not False:
        raise ProfileError("autoProviders must be false")
    # OpenClaw bundles about 30 skills (browser, github, notion and more). An empty
    # allowlist turns every bundled skill off; workspace skills are unaffected.
    if (cfg.get("skills") or {}).get("allowBundled") != []:
        raise ProfileError("bundled skills must be off: set skills.allowBundled to []")
    # Plugin skills load with their plugin, so plugins whose tools are denied stay off.
    for plugin in OFF_PLUGINS:
        if entries.get(plugin) != {"enabled": False}:
            raise ProfileError(f"plugin {plugin} must be off (its skills reach the prompt)")
    directory = Path(shell["command"]).parent
    plugin_dir = directory / "extensions/say-uncheese"
    files = [plugin_dir / name for name in PLUGIN_FILES]
    paths = _plugin_paths(directory)
    entry = entries["say-uncheese"]
    config = entry.get("config") if isinstance(entry, dict) else None
    if (
        not directory.is_absolute()
        or plugins.get("enabled", True) is not True
        or "say-uncheese" in plugins.get("deny", [])
        or ("allow" in plugins and "say-uncheese" not in plugins["allow"])
        or plugins.get("load")
        or not isinstance(entry, dict)
        or entry.get("enabled") is not True
        or not isinstance(config, dict)
        or not re.fullmatch("[0-9a-f]{64}", str(config.get("session_salt")))
        or config != paths | {"session_salt": config["session_salt"]}
        or any(Path(path).is_symlink() for path in paths.values())
        or plugin_dir.parent.is_symlink()
        or plugin_dir.is_symlink()
        or any(path.is_symlink() or not path.is_file() for path in files)
    ):
        raise ProfileError("say-uncheese must be installed and enabled with its profile paths")


def _validate_state(state: dict) -> None:
    if (
        not isinstance(state, dict)
        or set(state) != {"revision", "withdrawn"}
        or type(state["revision"]) is not int
        or not 0 <= state["revision"] < 2**53
        or not isinstance(state["withdrawn"], list)
        or not all(isinstance(path, str) and path for path in state["withdrawn"])
    ):
        raise ProfileError("invalid picture withdrawal state")


def _write_state(path: Path, revision: int, paths: list[str]) -> None:
    state = {"revision": revision, "withdrawn": paths}
    _validate_state(state)
    data = json.dumps(state).encode()
    if len(data) > STATE_MAX:
        raise ProfileError("picture withdrawal state too large")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(data)
            tmp.close()
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def _lock_refusal(out) -> str | None:
    """Only the CLI's pre-dispatch refusals are safe to replay."""
    if out.returncode != 1:
        return None
    if out.stdout.strip():
        try:
            data = json.loads(out.stdout)
        except ValueError:
            return None
        if not isinstance(data, dict) or set(data) != {"ok", "error"}:
            return None  # A result with turn output may already have run.
        match data:
            case {"ok": False, "error": {"type": "cli_error", "message": str(message)}}:
                if message.startswith("Another local OpenClaw command (PID ") and (
                    "is using your data" in message
                ):
                    return message
    else:
        text = out.stderr.lower()
        if all(
            part in text
            for part in (
                "update lease",
                "openclaw.sqlite",
                "live process",
                "retry when it finishes",
            )
        ):
            return out.stderr.strip()[-400:]
    return None


_SCAN_CHUNK = 1 << 20
_SCAN_FAILED = "the helper profile folder could not be scanned"


def _scan_failed(_error: OSError) -> None:
    raise ProfileError(_SCAN_FAILED) from None


def _holds(root: Path, secret: bytes) -> bool:
    """Search every regular file under root for secret, without following links.

    Files are read in chunks with an overlap, so a large database costs little memory and
    a key across a chunk boundary is still found. Any listing or read error raises one
    fixed ProfileError: an unreadable part never passes as clean, and no file name, which
    could hold the key, reaches the message.
    """
    keep = len(secret) - 1
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        for top, _dirs, files in os.walk(root, onerror=_scan_failed):
            for name in files:
                path = os.path.join(top, name)
                try:
                    # Sockets, pipes and links hold no saved text; opening a socket fails.
                    if not stat.S_ISREG(os.lstat(path).st_mode):
                        continue
                    fd = os.open(path, flags)
                except FileNotFoundError:
                    continue  # Removed after listing, so it holds nothing now.
                with os.fdopen(fd, "rb") as fh:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        continue
                    tail = b""
                    while chunk := fh.read(_SCAN_CHUNK):
                        data = tail + chunk
                        if secret in data:
                            return True
                        tail = data[len(data) - keep :]
    except OSError:
        raise ProfileError(_SCAN_FAILED) from None
    return False


def route_key(route: ModelRoute) -> str | None:
    """The hosted route's key from the environment, or None for a route without one.

    A missing or blank key raises before any process starts.
    """
    if not (name := route.auth_env):
        return None
    value = os.environ.get(name)
    if not value or not value.strip():
        raise ProfileError(f"Missing {name}")
    return value.strip()


@dataclass
class HelperProfile:
    gateway: Gateway
    model: ModelRoute
    image: str
    base_policy: Path
    name: str = "helpers"
    extensions: Path = EXTENSIONS
    openclaw: Path = OPENCLAW
    proxy_port: int | None = None
    session_salt: str = field(default_factory=lambda: secrets.token_hex(32), repr=False)
    dir: Path | None = field(default=None, init=False)
    _reserved: Path | None = field(default=None, init=False)
    _stop: Event = field(default_factory=Event, init=False, repr=False)

    def env(self) -> dict[str, str]:
        route_key(self.model)
        return self.gateway.env()

    def directory(self, home: Path) -> Path:
        """A cold owner needs the profile directory before the gateway starts."""
        path = home / f".openclaw-{self.name}"
        if self.dir is None and self._reserved is None:
            path.mkdir(mode=0o700)
            self._reserved = path
        if path != (self.dir or self._reserved) or path.is_symlink():
            raise ProfileError("Unexpected helper profile directory.")
        return path

    def build(self) -> Path:
        if self.dir is not None:
            raise ProfileError("profile already built")
        if not self.openclaw.exists():
            raise ProfileError(f"missing {self.openclaw}; install OpenClaw")
        if not (self.extensions / "openshell").is_dir():
            raise ProfileError(f"missing the OpenShell plugin under {self.extensions}")
        env = self.env()
        home = Path(env["HOME"])

        pdir = self.directory(home)
        wrap = pdir / "openshell-wrap.sh"
        wrap.write_text(
            "#!/bin/sh\n"
            f"export HOME={shlex.quote(str(home))} OPENSHELL_TELEMETRY_ENABLED=false "
            f"OPENSHELL_LOCAL_TLS_DIR={shlex.quote(env['OPENSHELL_LOCAL_TLS_DIR'])}\n"
            "unset OPENSHELL_GATEWAY OPENSHELL_GATEWAY_ENDPOINT REQUESTY_API_KEY\n"
            f'exec {shlex.quote(str(self.gateway.cli))} "$@"\n'
        )
        wrap.chmod(0o700)

        # The plugin requires a policy file owned by us, not writable by others,
        # not hardlinked, and outside every agent workspace.
        policies = pdir / "policies"
        policies.mkdir(mode=0o700)
        policy = policies / self.base_policy.name
        shutil.copyfile(self.base_policy, policy)
        policy.chmod(0o644)

        cfg = render(
            {
                "MODEL_ID": self.model.model_id,
                "OPENSHELL_WRAPPER": str(wrap),
                "GATEWAY_NAME": self.gateway.name,
                "SANDBOX_IMAGE": self.image,
                "BASE_POLICY": str(policy),
            }
        )
        cfg["plugins"]["entries"]["say-uncheese"]["config"]["session_salt"] = self.session_salt
        provider = self.model.provider
        if self.proxy_port is not None or self.model.auth_env:
            # ModelProxy owns the upstream path, including Requesty's /v1.
            # Hosted profiles default to the local proxy port to keep the key on the host.
            port = self.proxy_port or DEFAULT_PROXY_PORT
            provider = provider | {"baseUrl": f"http://127.0.0.1:{port}"}
        if self.proxy_port is not None:
            provider["headers"] = {"X-Workshop-Helper": self.name}
        cfg["models"] = {"providers": {self.model.provider_id: provider}}
        extensions = pdir / "extensions"
        shutil.copytree(self.extensions, extensions, symlinks=True)
        install_plugin(extensions)
        check(cfg)
        _write_state(pdir / "withdrawn.json", 0, [])
        (pdir / "openclaw.json").write_text(json.dumps(cfg, indent=2) + "\n")
        workspace = pdir / "workspace"
        workspace.mkdir()
        shutil.copyfile(AGENTS_MD, workspace / "AGENTS.md")
        # OpenClaw loads workspace skills; the sandbox receives them with the workspace.
        shutil.copytree(
            SKILLS, workspace / "skills", ignore=shutil.ignore_patterns("__pycache__", "*.pyc")
        )
        self.dir = pdir
        return pdir

    def withdraw(self, revision: int, paths: list[str]) -> None:
        """Replace the full list. Lock a separate file because the state changes inode."""
        if self.dir is None:
            raise ProfileError("build the profile first")
        path = self.dir / "withdrawn.json"
        flags = os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(self.dir / "withdrawn.lock", flags | os.O_CREAT | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                with os.fdopen(os.open(path, os.O_RDONLY | flags), "rb") as saved:
                    if not stat.S_ISREG(os.fstat(saved.fileno()).st_mode):
                        raise ProfileError("invalid picture withdrawal file")
                    data = saved.read(STATE_MAX + 1)
                if len(data) > STATE_MAX:
                    raise ProfileError("picture withdrawal state too large")
                state = json.loads(data.decode())
            except (OSError, ValueError, RecursionError):
                raise ProfileError("cannot read the picture withdrawal state") from None
            _validate_state(state)
            if type(revision) is not int or revision < state["revision"]:
                raise ProfileError("invalid or older withdrawal revision")
            _write_state(path, revision, paths)

    def run(self, *args: str, timeout: float = 900.0) -> subprocess.CompletedProcess:
        if self.dir is None:
            raise ProfileError("build the profile first")
        deadline = time.monotonic() + 60
        delay = 1
        if args[0] == "agent":
            self._stop.clear()  # A stop covers every retry below, never a later turn.
        while True:
            key = route_key(self.model)
            command = [str(self.openclaw), "--profile", self.name, *args]
            env = self.gateway.env()
            try:
                if args[0] == "agent":
                    out = _run_turn(command, env=env, timeout=timeout, stop=self._stop)
                else:
                    out = subprocess.run(
                        command,
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=timeout,
                        check=False,
                    )
            except subprocess.TimeoutExpired as exc:
                # Partial output is unscrubbed; drop it so no caller can save it.
                exc.output = exc.stderr = None
                raise
            finally:
                # Check even after a timeout. A provider could echo the host credential.
                if key and _holds(self.dir, key.encode()):
                    raise ProfileError(
                        f"{self.model.auth_env} was found in the helper profile folder"
                    )
            # The runner saves both streams, including errors from the provider.
            if key:
                placeholder = self.model.provider["apiKey"]
                out.stdout = out.stdout.replace(key, placeholder)
                out.stderr = out.stderr.replace(key, placeholder)
            reason = _lock_refusal(out)
            if not reason:
                return out
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(delay, remaining))
            if time.monotonic() >= deadline:
                raise ProfileError(reason)
            delay = min(2 * delay, 8)

    def stop_turn(self) -> None:
        """Ask the helper's running turn to end. Its sandbox, session and records stay."""
        self._stop.set()

    def agent_turn(self, session_key: str, message: str, timeout_s: int = 600):
        msg = self.dir / "message.txt"
        msg.write_text(message)
        return self.run(
            "agent", "--local", "--session-key", session_key, "--json",
            "--message-file", str(msg), "--timeout", str(timeout_s),
            timeout=timeout_s + 60,
        )  # fmt: skip

    def transcript(self, session_id: str) -> list[dict]:
        """One session's transcript events in order, read-only from OpenClaw's agent database.

        The gateway deletes its state folder (this profile included) at teardown, so a
        caller that needs the agent's tool calls as evidence must read them first.
        """
        if self.dir is None:
            raise ProfileError("build the profile first")
        db = self.dir / "agents/main/agent/openclaw-agent.sqlite"
        key = route_key(self.model)
        # Tool output comes from inside the sandbox. SQLite loads a whole value for most
        # functions on it, so sizes come first from octet_length() and length() on the blob
        # (neither loads the value), then each value is loaded alone, and only when it is
        # under its load cap. The session also has a total byte budget.
        listing = (
            "SELECT rowid, seq, created_at, message_role, "
            "octet_length(event_json), octet_length(event_zstd) "
            "FROM transcript_events WHERE session_id = ? ORDER BY seq, rowid LIMIT ?"
        )
        events: list[dict] = []
        kept = 0
        spent = 0
        stop = None
        con = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
        try:
            found = con.execute(listing, (session_id, TRANSCRIPT_EVENTS_MAX + 1)).fetchall()
            for rowid, seq, created_at, role, size, packed_size in found:
                if kept == TRANSCRIPT_EVENTS_MAX:
                    stop = "events"
                    break
                row = {"session_id": session_id, "seq": seq, "created_at": created_at}
                row["message_role"] = role
                if size is None and packed_size is not None:
                    if packed_size > TRANSCRIPT_PACKED_MAX:
                        events.append(row | {"event": None, "packed_too_large": True})
                        kept += 1
                        continue
                    packed = _load_value(con, "event_zstd", TRANSCRIPT_PACKED_MAX, rowid)
                    if packed is None:
                        events.append(row | {"event": None, "missing": True})
                        kept += 1
                        continue
                    got = _unpack_capped(packed)
                    if got is None:
                        events.append(row | {"event": None, "unpack_error": True})
                        kept += 1
                        continue
                    data, cut = got
                elif size is not None:
                    if size > TRANSCRIPT_TEXT_MAX:
                        events.append(row | {"event": None, "too_large": True, "bytes": size})
                        kept += 1
                        continue
                    head = _load_value(con, "event_json", TRANSCRIPT_TEXT_MAX, rowid)
                    if head is None:
                        events.append(row | {"event": None, "missing": True})
                        kept += 1
                        continue
                    data = head
                    cut = len(data) > TRANSCRIPT_EVENT_MAX
                else:
                    data, cut = b"", False
                raw, cut = _kept_text(data, cut)
                if key and key in raw:
                    safe = raw.replace(key, self.model.provider["apiKey"])
                    raw, cut = _kept_text(safe.encode("utf-8"), cut)
                cost = len(raw.encode("utf-8"))
                if spent + cost > TRANSCRIPT_SESSION_MAX:
                    stop = "bytes"
                    break
                spent += cost
                kept += 1
                if cut:
                    # A cut event is never parsed as if it were whole.
                    row |= {"event": raw, "truncated": True}
                else:
                    try:
                        row["event"] = json.loads(raw) if raw else None
                    except (ValueError, RecursionError):
                        row["event"] = raw
                events.append(row)
        finally:
            con.close()
        if stop:
            events.append(
                {
                    "session_id": session_id,
                    "transcript_truncated": True,
                    "kept": kept,
                    "reason": stop,
                }
            )
        return events

    def explain(self, session_key: str) -> dict:
        out = self.run("sandbox", "explain", "--session", session_key, "--json", timeout=120)
        if out.returncode != 0:
            raise ProfileError.from_cli("sandbox explain", out)
        return json.loads(out.stdout)

    def sandboxes(self) -> dict[str, list[str]]:
        """Map each session key to every OpenShell runtime name OpenClaw's registry holds for it.

        `sandbox explain` does not name the runtime; the registry's sessionKey is the
        session key plus a workspace suffix. Every record is kept, so a caller can
        check that a session has exactly one sandbox.
        """
        out = self.run("sandbox", "list", "--json", timeout=120)
        if out.returncode != 0:
            raise ProfileError.from_cli("sandbox list", out)
        found: dict[str, list[str]] = {}
        for c in json.loads(out.stdout).get("containers", []):
            if c.get("backendId") != "openshell":
                continue
            key = str(c.get("sessionKey", "")).split(":workspace:")[0]
            names = found.setdefault(key, [])
            if str(c["containerName"]) not in names:
                names.append(str(c["containerName"]))
        return found
