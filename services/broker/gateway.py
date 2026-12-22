"""Boot and tear down one OpenShell gateway for Say Uncheese.

One gateway per run: Docker compute driver, mutual TLS, telemetry off, and three
settings at gateway scope (so no sandbox can override them):

- agent_policy_proposals_enabled = true   (helpers may ask for access)
- proposal_approval_mode = manual         (a person decides every request)
- ocsf_json_enabled = true                (full OCSF JSON events in the logs)

Teardown removes the state folder only after both children exit.
`leftover_containers()` compares Docker's container list with the one taken before boot.

LP14b covers quarantine when an allowed write commits after a later withdrawal.
"""

from __future__ import annotations

import fcntl
import json
import os
import platform
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path

import grpc

from services.guard import guard, ledger_adapter
from services.guard.gen import gateway_interceptor_pb2 as pb
from services.guard.gen import gateway_interceptor_pb2_grpc as rpc

STATE_ROOT = Path("/tmp")
# A new home is unheld for a moment between mkdtemp and its handle (reserve_home).
# The start-up sweep leaves any folder changed more recently than this.
STATE_MIN_AGE = 60.0
GUARD_BINDINGS = 18
GUARD_INIT_LINE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z  INFO "
    r"openshell_gateway_interceptors::plan: gateway interceptors initialized "
    rf"bindings={GUARD_BINDINGS} profile_sources=0$",
    re.MULTILINE,
)

GATEWAY_SETTINGS = {
    "agent_policy_proposals_enabled": "true",
    "proposal_approval_mode": "manual",
    "ocsf_json_enabled": "true",
}

_CHILD_SETTINGS = {
    "PATH",
    "TMPDIR",
    "LANG",
    "LANGUAGE",
    "LC_ALL",
    "LC_COLLATE",
    "LC_CTYPE",
    "LC_MESSAGES",
    "LC_MONETARY",
    "LC_NUMERIC",
    "LC_TIME",
    "LC_ADDRESS",
    "LC_IDENTIFICATION",
    "LC_MEASUREMENT",
    "LC_NAME",
    "LC_PAPER",
    "LC_TELEPHONE",
    "DOCKER_CONTEXT",
    "DOCKER_HOST",
    "DOCKER_TLS_VERIFY",
    "DOCKER_CERT_PATH",
    "DOCKER_API_VERSION",
    "OPENSHELL_PREFIX",
    "OPENCLAW_BIN",
    "SAY_UNCHEESE_OPENCLAW_EXTENSIONS",
}


def child_env() -> dict[str, str]:
    """Inherit only runtime settings. The gateway supplies its own home and TLS paths."""
    private = os.environ.get("SAY_UNCHEESE_PICTURE_TOKEN_ENV")
    return {
        name: os.environ[name] for name in os.environ if name != private and name in _CHILD_SETTINGS
    }


# A supervisor's full OCSF event line: RFC 3339 UTC time, the token, one JSON object.
OCSF_JSON_LINE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z OCSF-JSON (\{.*\})$")


def ocsf_records(stream: str) -> list[str]:
    """Split an OCSF stream into records on "\n" only.

    str.splitlines() also breaks on U+2028, U+2029, U+0085 and other separators
    that may appear unescaped inside a JSON string the agent influences (a host or
    path), which would let one record smuggle a second, forged one.
    """
    return [r[:-1] if r.endswith("\r") else r for r in stream.split("\n")]


# openshell 0.1.12 refuses longer names: "name exceeds maximum length (21 > 19)" (su-worker).
SANDBOX_NAME_MAX = 19


class GatewayError(RuntimeError):
    """A gateway step failed. The message names the step and the evidence file."""


def _interceptor_config(endpoint: str) -> str:
    manifest = Path(ledger_adapter.__file__).with_name("manifest.toml")
    (entry,) = tomllib.loads(manifest.read_text())["openshell"]["gateway"]["interceptors"]
    entry["grpc_endpoint"] = endpoint
    bindings = entry.pop("bindings")
    if len(bindings) != GUARD_BINDINGS:
        raise GatewayError(f"expected {GUARD_BINDINGS} guard bindings in {manifest.name}")
    # The manifest values are strings and lists of strings, also valid JSON.
    lines = []
    for table, rows in (("interceptors", [entry]), ("interceptors.bindings", bindings)):
        for row in rows:
            lines.append(f"\n[[openshell.gateway.{table}]]")
            lines.extend(f"{key} = {json.dumps(value)}" for key, value in row.items())
    return "\n".join(lines) + "\n"


def default_prefix() -> Path:
    env = os.environ.get("OPENSHELL_PREFIX")
    if env:
        return Path(env)
    for p in (Path.home() / ".local/opt/openshell", Path.home() / ".local/opt/openshell-0.1.12"):
        if (p / "bin/openshell").exists():
            return p
    return Path.home() / ".local/opt/openshell"


def network_mode() -> str:
    # On Linux a bridge-networked supervisor cannot reach a gateway bound to
    # loopback (OpenShell: ControlSupervisorStartFailed). Docker Desktop on macOS
    # reaches the host through its bridge.
    return "host" if platform.system() == "Linux" else "bridge"


def _remove_tree(root: Path) -> None:
    """Remove a state tree that may hold read-only copies of the release.

    deploy.sh installs the release read-only and copytree keeps those modes, so a
    helper profile can hold r-x folders that rmtree cannot empty. Give the owner
    full access on real directories first, the root before its children. Never
    follow a link: a link as the root is left for rmtree, which refuses it.
    """

    def owner_access(path) -> bool:
        info = os.lstat(path)
        if not stat.S_ISDIR(info.st_mode):
            return False
        if info.st_mode & stat.S_IRWXU != stat.S_IRWXU:
            os.chmod(path, stat.S_IMODE(info.st_mode) | stat.S_IRWXU)
        return True

    if owner_access(root):
        for top, dirs, _files in os.walk(root, followlinks=False):
            for name in dirs:
                owner_access(os.path.join(top, name))
    shutil.rmtree(root)


def _busy_state_names(root: Path, proc_root: Path, uid: int) -> set[str] | None:
    """Read Linux's absolute link targets once, without opening any target.

    None means use is unknown: no link was readable, or a process of this user
    hid its links (a non-dumpable process can still hold a room open).
    """
    prefix = os.path.join(root, "")
    busy = set()
    seen_link = False
    for process in proc_root.iterdir():
        if not process.name.isdecimal():
            continue
        # Processes can exit or close individual files while we scan.
        try:
            mine = os.lstat(process).st_uid == uid
        except (FileNotFoundError, ProcessLookupError):
            continue
        links = [process / "cwd", process / "root"]
        try:
            links.extend((process / "fd").iterdir())
        except (FileNotFoundError, ProcessLookupError):
            pass
        except PermissionError:
            if mine:
                return None
        for link in links:
            try:
                target = os.readlink(link)
            except (FileNotFoundError, ProcessLookupError):
                continue
            except PermissionError:
                if mine:
                    return None
                continue
            seen_link = True
            if target.startswith(prefix):
                busy.add(target[len(prefix) :].partition("/")[0])
    # Even an idle worker should see its own links on a mounted procfs.
    return busy if seen_link else None


def sweep_stale_state(
    root: Path | None = None, uid: int | None = None, *, proc_root: Path = Path("/proc")
) -> int:
    """Remove unused gateway homes under the workshop lock, before any room starts."""
    root = STATE_ROOT if root is None else Path(root).absolute()
    uid = os.getuid() if uid is None else uid
    try:
        if not stat.S_ISDIR(os.lstat(root).st_mode):
            return 0
        candidates = {}
        settled = time.time() - STATE_MIN_AGE
        for path in root.iterdir():
            # CPython 3.12 tempfile._RandomNameSequence uses eight of these characters.
            if not re.fullmatch(r"su\.[a-z0-9_]{8}", path.name):
                continue
            with suppress(OSError):
                info = os.lstat(path)
                if stat.S_ISDIR(info.st_mode) and info.st_uid == uid and info.st_mtime <= settled:
                    candidates[path] = info
        if not candidates:
            return 0
        busy = _busy_state_names(root, proc_root, uid)
        if busy is None:
            return 0
    except OSError:
        # Without a process view (including macOS), use is unknown.
        return 0

    removed = 0
    for path, original in candidates.items():
        if path.name in busy:
            continue
        try:
            # Do not act on a replacement that appeared during the process scan.
            current = os.lstat(path)
            if current.st_uid != uid or not os.path.samestat(original, current):
                continue
            _remove_tree(path)
            removed += 1
        except Exception:
            # One broken tree must not block startup or expose a private path.
            continue
    return removed


@dataclass
class Gateway:
    port: int = 17691
    name: str = "su-gw"
    prefix: Path = field(default_factory=default_prefix)
    evidence: Path | None = None
    settings: dict[str, str] = field(default_factory=lambda: dict(GATEWAY_SETTINGS))
    ready_timeout: float = 120.0
    guard_ledger: Path | None = None

    def __post_init__(self) -> None:
        self.prefix = Path(self.prefix)
        if self.guard_ledger is not None:
            self.guard_ledger = Path(self.guard_ledger).absolute()
        self._ledger_path: Path | None = None
        self.cli = self.prefix / "bin/openshell"
        self.gw_bin = self.prefix / "bin/openshell-gateway"
        self.state: Path | None = None
        self._state_handle: int | None = None
        self._reserved = False
        self.proc: subprocess.Popen | None = None
        self._guard: subprocess.Popen | None = None
        self._decisions: tuple[Path, int] | None = None
        self.sandboxes: list[str] = []
        self.containers_before: set[str] = set()
        self._log = None
        self._ready = False

    # -- environment -------------------------------------------------------------
    def env(self) -> dict[str, str]:
        if self.state is None:
            raise GatewayError("gateway not started")
        home = self.state / "home"
        env = child_env()
        env.update(
            HOME=str(home),
            OPENSHELL_TELEMETRY_ENABLED="false",
            OPENSHELL_LOCAL_TLS_DIR=str(home / ".local/state/openshell/tls"),
        )
        return env

    def run(self, *args: str, check: bool = True, timeout: float = 120.0, gw: bool = True):
        cmd = [str(self.cli), *(["-g", self.name] if gw else []), *args]
        out = subprocess.run(
            cmd, env=self.env(), capture_output=True, text=True, timeout=timeout, check=False
        )
        if check and out.returncode != 0:
            raise GatewayError(
                f"openshell {' '.join(args[:3])} failed: {out.stderr.strip()[-400:]}"
            )
        return out

    def _save(self, name: str, text: str) -> None:
        if self.evidence is not None:
            self.evidence.mkdir(parents=True, exist_ok=True)
            # Replace old copies so their permissions never apply to new evidence.
            fd, temporary = tempfile.mkstemp(dir=self.evidence)
            try:
                with os.fdopen(fd, "w") as output:
                    os.fchmod(fd, 0o600)
                    output.write(text)
                os.replace(temporary, self.evidence / name)
            finally:
                Path(temporary).unlink(missing_ok=True)

    def _save_mode(self, guarded: bool) -> None:
        mode = {"guarded": guarded, "bindings": GUARD_BINDINGS if guarded else 0}
        self._save("mode.json", json.dumps(mode) + "\n")

    def _reset_mode(self) -> None:
        # Even if the next write fails, leave no positive record behind.
        if self.evidence is not None:
            (self.evidence / "mode.json").unlink(missing_ok=True)
        self._save_mode(False)

    # -- lifecycle ---------------------------------------------------------------
    def reserve_home(self) -> Path:
        """Reserve the private profile home before grant without starting the gateway."""
        if self.state is None:
            # The Docker driver binds a Unix socket under HOME (macOS SUN_LEN).
            state = Path(tempfile.mkdtemp(prefix="su.", dir=STATE_ROOT))
            handle = None
            try:
                # Hold the folder open until stop(). A reserved home has no process in
                # it before grant; sweep_stale_state keeps any folder a process holds open.
                handle = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
                (state / "home").mkdir(mode=0o700)
            except BaseException:
                # Leave no folder or handle behind, and no half-set state for a retry.
                # rmdir needs no file handle, so this works even when they ran out.
                try:
                    if handle is not None:
                        os.close(handle)
                finally:
                    with suppress(OSError):
                        with suppress(FileNotFoundError):
                            os.rmdir(state / "home")
                        os.rmdir(state)
                raise
            self.state, self._state_handle, self._reserved = state, handle, True
        return self.state / "home"

    def start(self) -> Gateway:
        if (self.state is not None and not self._reserved) or any(
            x is not None for x in (self.proc, self._guard, self._log)
        ):
            raise GatewayError("gateway already owns resources")
        self._reset_mode()
        try:
            self._ledger_path = self.guard_ledger.resolve() if self.guard_ledger else None
            return self._start()
        except BaseException as exc:
            try:
                self._reset_mode()
            except Exception as error:
                exc.add_note(f"Failed to reset gateway mode: {error}")
            # A failed __enter__ never gets a matching __exit__.
            report = self.stop()
            if report["errors"]:
                exc.add_note(f"Gateway cleanup errors: {report['errors']}")
            raise

    @property
    def decisions_since(self) -> tuple[Path, int] | None:
        """The guarded gateway's decision file and starting byte offset.

        Earlier decisions belong to a gateway that has exited. Every guarded gateway
        holds gateway.lock for its lifetime and the next start must acquire it first.
        """
        return self._decisions if self._ready else None

    def _start_guard(self, tls: Path) -> str:
        ledger = self._ledger_path
        assert self.state is not None and ledger is not None
        sock = self.state / "guard/guard.sock"
        sock.parent.mkdir(mode=0o700)
        endpoint = f"unix://{sock}"
        config = _interceptor_config(endpoint)
        # Guard reads fail closed on a missing ledger, even for the first settings write.
        with ledger_adapter.locked(ledger, initialize=True):
            # The guard appends beside the ledger. A reused ledger can have older runs.
            decisions = ledger.with_name("decisions.jsonl")
            self._decisions = (decisions, decisions.stat().st_size if decisions.exists() else 0)
        key = tls / "client/tls.key"
        key.chmod(0o600)
        env = self.env()
        # This checkout is not installed. Use the repo root and ignore Python env and user site.
        with (self.state / "guard.log").open("w") as log:
            self._guard = subprocess.Popen(
                [sys.executable, "-B", "-E", "-s", "-m", "services.guard.guard",
                 "--ledger", str(ledger), "--listen", endpoint,
                 "--gateway", f"127.0.0.1:{self.port}", "--gateway-ca", str(tls / "ca.crt"),
                 "--gateway-client-cert", str(tls / "client/tls.crt"),
                 "--gateway-client-key", str(key)],
                cwd=Path(__file__).resolve().parents[2], env=env,
                stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
            )  # fmt: skip
        deadline = time.monotonic() + min(self.ready_timeout, 10)
        while True:
            if self._guard.poll() is not None:
                raise GatewayError("guard exited before opening guard socket (guard.log)")
            if sock.is_socket():
                return config
            if time.monotonic() >= deadline:
                raise GatewayError(f"timed out waiting for guard socket {sock} (guard.log)")
            time.sleep(0.05)

    def _start(self) -> Gateway:
        for b in (self.cli, self.gw_bin):
            if not b.exists():
                raise GatewayError(f"missing {b}; install OpenShell (scripts/install_openshell.sh)")
        self.containers_before = set(docker_container_ids())
        home = self.reserve_home()
        self._reserved = False
        tls = home / ".local/state/openshell/tls"
        tls.mkdir(parents=True)
        gen = subprocess.run(
            [str(self.gw_bin), "generate-certs", "--output-dir", str(tls),
             "--server-san", "host.openshell.internal"],
            env=self.env(), capture_output=True, text=True, timeout=60, check=False,
        )  # fmt: skip
        self._save("certs.txt", f"generate-certs exit {gen.returncode}\n")
        if gen.returncode != 0:
            raise GatewayError("generate-certs failed (certs.txt)")
        if self._ledger_path is None:
            self._launch(tls, ())
        else:
            lock = self._ledger_path.with_name("gateway.lock")
            lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with os.fdopen(os.open(lock, os.O_CREAT | os.O_RDWR, 0o600), "r+b") as held:
                try:
                    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise GatewayError(f"another gateway may still hold {lock}") from None
                self._launch(tls, (held.fileno(),))
            # Closing our copy leaves only the gateway and its descendants holding the lock.
        self.run("gateway", "add", f"https://127.0.0.1:{self.port}", "--local",
                 "--name", self.name, gw=False)  # fmt: skip
        deadline = time.monotonic() + self.ready_timeout
        while True:
            if self.proc.poll() is not None:
                raise GatewayError(f"gateway exited early ({self.tail_log()})")
            if self.run("status", check=False, timeout=20).returncode == 0:
                break
            if time.monotonic() > deadline:
                raise GatewayError(f"gateway not ready after {self.ready_timeout:.0f} s")
            time.sleep(2)
        if self._ledger_path is not None:
            with lock.open("r+b") as probe:
                try:
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    pass
                else:
                    raise GatewayError(f"gateway dropped {lock} during startup")
            if not self.guard_alive():
                raise GatewayError("guard unavailable during startup. Check guard.log and restart")
            log = (self.state / "gateway.log").read_text()
            if not GUARD_INIT_LINE.search(log):
                raise GatewayError(
                    f"gateway.log missing interceptor plan with bindings={GUARD_BINDINGS}"
                )
        self._ready = True
        for key, value in self.settings.items():
            self.run("settings", "set", "--global", "--key", key, "--value", value, "--yes")
        if self._ledger_path is not None:
            if not self.guarded:
                raise GatewayError("guard lost during setup. Check guard.log and restart")
            self._save_mode(True)
            if not self.guarded:
                raise GatewayError("guard lost while saving mode. Check guard.log and restart")
        return self

    def _launch(self, tls: Path, pass_fds: tuple[int, ...]) -> None:
        assert self.state is not None
        interceptor = self._start_guard(tls) if self._ledger_path is not None else ""
        toml = self.state / "gateway.toml"
        # ocsf_log: gateway-origin OCSF events (approvals, rejections, who made each
        # change) as JSONL. audit.capture_setting_values records the value each
        # settings change set. Supervisor network events go to `docker logs`.
        toml.write_text(
            "[openshell]\nversion = 2\n\n"
            '[openshell.gateway]\ncompute_driver = "docker"\n'
            f'name = "{self.name}"\n\n'
            "[openshell.gateway.ocsf_log]\n"
            f'path = "{self.ocsf_jsonl_path()}"\n'
            'rotation = "never"\n\n'
            "[openshell.gateway.audit]\n"
            "capture_setting_values = true\n\n"
            "[openshell.drivers.docker]\n"
            'socket_path = "/var/run/docker.sock"\n'
            f'supervisor_network_mode = "{network_mode()}"\n' + interceptor
        )
        self._log = open(self.state / "gateway.log", "w")  # noqa: SIM115 (closed in stop)
        self.proc = subprocess.Popen(
            [str(self.gw_bin), "--config", str(toml), "--port", str(self.port)],
            env=self.env(), stdout=self._log, stderr=subprocess.STDOUT,
            start_new_session=True, pass_fds=pass_fds,
        )  # fmt: skip

    def tail_log(self, n: int = 20) -> str:
        if self.state is None or not (self.state / "gateway.log").exists():
            return ""
        return "\n".join((self.state / "gateway.log").read_text().splitlines()[-n:])

    def global_settings(self) -> str:
        return self.run("settings", "get", "--global").stdout

    def _children_alive(self) -> bool:
        return all(child is not None and child.poll() is None for child in (self.proc, self._guard))

    def guard_alive(self) -> bool:
        """Check both children before and after asking the guard to identify itself."""
        if self.state is None or not self._children_alive():
            return False
        sock = self.state / "guard/guard.sock"
        try:
            if not sock.is_socket():
                return False
            request = pb.DescribeRequest()
            request.gateway.protocol_version.major = 1
            request.gateway.supported_capabilities.append(guard.CAPABILITY)
            with grpc.insecure_channel(f"unix://{sock}") as channel:
                manifest = rpc.GatewayInterceptorStub(channel).Describe(request, timeout=1)
        except (OSError, grpc.RpcError):
            return False
        return (
            manifest.name == guard.NAME
            and manifest.failure_policy == "fail_closed"
            and len(manifest.bindings) == GUARD_BINDINGS
            and self._children_alive()
        )

    @property
    def guarded(self) -> bool:
        """Report current readiness. mode.json records the startup check only."""
        return self._ready and self.guard_alive()

    def _check_ledger(self, ledger: Path | None) -> None:
        """Keep the owner record accurate if the guard dies during a change.

        The gateway itself refuses every guarded write while the guard is down
        (fail_closed). This check protects the record of the owner's decision.
        """
        if ledger is None or self.guard_ledger is None:
            raise GatewayError("set guard_ledger and restart the gateway")
        if ledger != self._ledger_path or ledger != self.guard_ledger.resolve():
            raise GatewayError("guard_ledger changed. Check the path and restart the gateway")
        if not self.guarded:
            raise GatewayError("guard unavailable. Check guard.log and restart the guarded gateway")

    def withdraw(self, host: str, port: int, method: str, path: str, *, reason: str) -> str:
        ledger = self._ledger_path
        self._check_ledger(ledger)
        rule = ledger_adapter.Rule(host, port, method, path)
        return ledger_adapter.change(
            ledger, "withdraw", reason, rule=rule, check_guard=self._check_ledger
        )["id"]

    def restore(self, id: str, *, reason: str) -> str:
        ledger = self._ledger_path
        self._check_ledger(ledger)
        return ledger_adapter.change(
            ledger, "restore", reason, rule_id=id, check_guard=self._check_ledger
        )["id"]

    def create_sandbox(self, name: str, image: str, policy: Path, timeout: float = 180.0) -> None:
        if len(name) > SANDBOX_NAME_MAX:
            raise GatewayError(f"Use a sandbox name of at most {SANDBOX_NAME_MAX} characters.")
        self.run("sandbox", "create", "--name", name, "--from", image, "--policy", str(policy),
                 "--no-auto-providers", "--detach", timeout=timeout)  # fmt: skip
        self.sandboxes.append(name)
        deadline = time.monotonic() + timeout
        while True:
            got = self.run("sandbox", "get", name, check=False, timeout=30).stdout
            if any(line.strip() == "Phase: Ready" for line in got.splitlines()):
                self._save(f"sandbox-{name}.txt", got)
                return
            if time.monotonic() > deadline:
                self._save(f"sandbox-{name}.txt", got)
                raise GatewayError(f"sandbox {name} not Ready after {timeout:.0f} s")
            time.sleep(2)

    def upload(self, name: str, src: Path, dest: str) -> None:
        self.run("sandbox", "upload", name, str(src), dest)

    def exec(self, name: str, *cmd: str, timeout: float = 120.0):
        return self.run("sandbox", "exec", name, "--", *cmd, check=False, timeout=timeout)

    def logs(self, name: str, n: int = 2000) -> str:
        return self.run("logs", "-n", str(n), name, check=False).stdout

    def ocsf_jsonl_path(self) -> Path:
        if self.state is None:
            raise GatewayError("gateway not started")
        return self.state / "gateway-ocsf.jsonl"

    def channel(self):
        """An mTLS gRPC channel to this gateway, with the client identity its CLI uses.

        generate-certs writes ca.crt, client/ and server/; the server certificate names
        127.0.0.1, so no target-name override is needed.
        """
        if self.state is None:
            raise GatewayError("gateway not started")
        tls = self.state / "home/.local/state/openshell/tls"
        creds = grpc.ssl_channel_credentials(
            root_certificates=(tls / "ca.crt").read_bytes(),
            private_key=(tls / "client/tls.key").read_bytes(),
            certificate_chain=(tls / "client/tls.crt").read_bytes(),
        )
        return grpc.secure_channel(f"127.0.0.1:{self.port}", creds)

    def gateway_ocsf_events(self) -> list[dict]:
        """Gateway-origin OCSF events (one JSON object per line in the JSONL file)."""
        path = self.ocsf_jsonl_path()
        if not path.exists():
            return []
        return [json.loads(line) for line in ocsf_records(path.read_text()) if line.strip()]

    def supervisor_containers(self, sandbox: str) -> list[str]:
        """The supervisor container of one sandbox this gateway created.

        Each sandbox runs as two containers: the workload (label
        openshell.ai/isolation-role=sandbox) and its trusted supervisor
        (isolation-role=supervisor). Only the supervisor's stream is evidence.
        """
        if sandbox not in self.sandboxes:
            raise GatewayError(f"{sandbox} was not created by this gateway")
        out = subprocess.run(
            ["docker", "ps", "-aq", "--no-trunc",
             "--filter", "label=openshell.ai/isolation-role=supervisor",
             "--filter", f"label=openshell.ai/sandbox-name={sandbox}"],
            env=child_env(), capture_output=True, text=True, timeout=30, check=False,
        )  # fmt: skip
        if out.returncode != 0:
            raise GatewayError(f"docker ps failed: {out.stderr.strip()[-200:]}")
        ours = set(self.leftover_containers())
        return [cid for cid in out.stdout.split() if cid in ours]

    def supervisor_ocsf_events(self, sandbox: str) -> list[dict]:
        """Full OCSF JSON events from one sandbox's supervisor.

        With ocsf_json_enabled on, the supervisor writes `<UTC time> OCSF-JSON {...}`
        to its own stderr. Only that stream of that container is read, and only
        lines that start with the timestamp and the token, so nothing the workload
        prints can pass as an event.
        """
        events: list[dict] = []
        for cid in self.supervisor_containers(sandbox):
            out = subprocess.run(
                ["docker", "logs", cid],
                env=child_env(),
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if out.returncode != 0:
                raise GatewayError(f"docker logs failed for {cid} (exit {out.returncode})")
            for line in ocsf_records(out.stderr):
                m = OCSF_JSON_LINE.fullmatch(line)
                if not m:
                    continue
                try:
                    obj = json.loads(m.group(1))
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict):
                    events.append(obj)
        return events

    @staticmethod
    def _terminate(proc: subprocess.Popen | None) -> None:
        if proc is None or proc.poll() is not None:
            return
        # The child can exit between poll and either signal. Still reap it.
        with suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=15)

    def stop(self) -> dict[str, object]:
        """Try each cleanup step and report failures without copying command output."""
        errors: list[str] = []
        sandboxes: list[str] = []
        settings: list[str] = []
        report: dict[str, object] = {
            "errors": errors,
            "sandboxes_deleted": sandboxes,
            "settings_deleted": settings,
            "settings_after_returncode": None,
        }

        @contextmanager
        def attempt(step: str):
            try:
                yield
            except Exception as exc:
                errors.append(f"{step}: {type(exc).__name__}")

        def delete_resources():
            for name in self.sandboxes:
                with attempt(f"sandbox delete {name}"):
                    self.run("sandbox", "delete", name, timeout=60)
                    sandboxes.append(name)
            for key in self.settings:
                with attempt(f"settings delete {key}"):
                    self.run("settings", "delete", "--global", "--key", key, "--yes", timeout=30)
                    settings.append(key)
            with attempt("settings get"):
                out = self.run("settings", "get", "--global", check=False)
                report["settings_after_returncode"] = out.returncode
                if out.returncode == 0:
                    report["settings_after"] = out.stdout
                else:
                    errors.append(f"settings get: exit {out.returncode}")

        def save_decisions():
            if self._decisions is None:
                return
            path, offset = self._decisions
            if self._guard is not None:
                report["decisions_copy"] = "deferred until guard exits"
            elif path.parent.resolve() == self.evidence.resolve():
                report["decisions_copy"] = "skipped because evidence and ledger share a directory"
            elif path.exists():
                with path.open("rb") as source:
                    source.seek(offset)
                    self._save(path.name, source.read().decode())
                report["decisions_copy"] = "saved"

        def close_files():
            try:
                with attempt("close gateway log"):
                    if self._log is not None:
                        self._log.close()
                        self._log = None
                if self.state is not None and self.evidence is not None:
                    for name in ("gateway.log", "gateway-ocsf.jsonl", "guard.log"):
                        with attempt(f"save {name}"):
                            path = self.state / name
                            if path.exists():
                                self._save(name, path.read_text())
                    with attempt("save decisions.jsonl"):
                        save_decisions()
            finally:
                for name, child in (("gateway", self.proc), ("guard", self._guard)):
                    if child is not None:
                        errors.append(f"{name} still running. Kept {self.state}. Retry stop()")
                if self.proc is None and self._guard is None and self.state is not None:
                    self._decisions = None
                    with attempt("remove gateway state"):
                        if self.state.exists():
                            _remove_tree(self.state)
                        if self.state.exists():
                            raise OSError("gateway state still exists")
                        report["state_removed"] = True
                        self.state = None
                        if self._state_handle is not None:
                            handle, self._state_handle = self._state_handle, None
                            os.close(handle)
                if self.state is not None:
                    report["state_removed"] = False
                    report["state_retained"] = str(self.state)

        try:
            with attempt("poll gateway"):
                if self._ready and self.proc is not None and self.proc.poll() is None:
                    delete_resources()
        finally:
            self._ready = False
            self.sandboxes.clear()
            try:
                with attempt("terminate gateway"):
                    self._terminate(self.proc)
                report["gateway_exit"] = None if self.proc is None else self.proc.returncode
                if report["gateway_exit"] is not None:
                    self.proc = None
                if self._guard is not None:
                    with attempt("terminate guard"):
                        self._terminate(self._guard)
                    report["guard_exit"] = self._guard.returncode
                    if self._guard.returncode is not None:
                        self._guard = None
            finally:
                close_files()
        return report

    def leftover_containers(self) -> list[str]:
        return sorted(set(docker_container_ids()) - self.containers_before)

    def __enter__(self) -> Gateway:
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()


def docker_container_ids(*filters: str) -> list[str]:
    out = subprocess.run(
        ["docker", "ps", "-aq", "--no-trunc", *filters],
        env=child_env(),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if out.returncode != 0:
        raise GatewayError(f"docker ps failed: {out.stderr.strip()[-200:]}")
    return [line for line in out.stdout.split() if line]


def remove_sandbox_containers() -> list[str]:
    """Remove each container that OpenShell made. Only for a host with no gateway left."""
    ours = ("--filter", "label=openshell.ai/managed-by=openshell")
    found = docker_container_ids(*ours)
    if found:
        subprocess.run(
            ["docker", "rm", "-f", *found],
            env=child_env(),
            capture_output=True,
            timeout=60,
            check=False,
        )
        # A container can go by itself meanwhile. Only the list tells what is left.
        if left := docker_container_ids(*ours):
            raise GatewayError(f"{len(left)} sandbox containers remain.")
    return found
