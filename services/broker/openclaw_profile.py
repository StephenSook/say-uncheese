"""Build one OpenClaw helper profile bound to one OpenShell gateway (plan task LP09).

Each workshop gets its own OpenShell gateway (services.broker.gateway) and, inside that
gateway's private HOME, its own OpenClaw profile. OpenClaw, the OpenShell CLI it calls
and the SSH proxy it opens therefore all see the same gateway registration, and nothing
is shared with another workshop.

What the profile enforces (checked by tests/broker/test_openclaw_profile.py and, against
a real OpenClaw, by tests/live/test_sandbox_explain.py):
- every session is sandboxed (`mode: all`) on the OpenShell backend, one sandbox per
  session (`scope: session`), created with `autoProviders: false` and the no-network
  base policy;
- inside the sandbox only exec, process, read, write and ls exist;
- web, media, UI, nodes, automation, messaging, memory, agent, session and plugin tool
  groups, secrets, code execution and the GitHub plugin are denied, and elevated exec
  is off, so no tool can reach the picture from the host (trap D26).

The template is parsed as JSON first and placeholders are replaced only where a whole
string value equals `${NAME}`, so a value can never inject configuration.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import sqlite3
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from services.broker.gateway import Gateway

REPO = Path(__file__).resolve().parents[2]
TEMPLATE = REPO / "openclaw/profile/config.json5.tmpl"
AGENTS_MD = REPO / "openclaw/profile/AGENTS.md"
SKILLS = REPO / "openclaw/skills"
OPENCLAW = Path(os.environ.get("OPENCLAW_BIN", Path.home() / ".local/opt/openclaw/bin/openclaw"))
EXTENSIONS = Path(
    os.environ.get("SAY_UNCHEESE_OPENCLAW_EXTENSIONS", Path.home() / ".openclaw-r2/extensions")
)
SANDBOX_TOOLS = ("exec", "process", "read", "write", "ls")
OFF_PLUGINS = ("browser", "canvas", "github")
# Bounds for reading an agent transcript as evidence (its tool output is sandbox data).
TRANSCRIPT_EVENT_MAX = 1 << 20  # UTF-8 bytes kept per event
TRANSCRIPT_EVENTS_MAX = 5000  # events kept per session


def _unpack_capped(packed: bytes) -> tuple[bytes, bool] | None:
    """Decompress one zstd event, reading at most TRANSCRIPT_EVENT_MAX + 1 bytes of output.

    Returns (bytes kept, cut) where cut says the event was longer than the cap, or None
    when zstd cannot unpack it.
    """
    with tempfile.NamedTemporaryFile() as src:
        src.write(packed)
        src.flush()
        with subprocess.Popen(
            ["zstd", "-dcq", src.name], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        ) as proc:
            out = proc.stdout.read(TRANSCRIPT_EVENT_MAX + 1)
            cut = len(out) > TRANSCRIPT_EVENT_MAX
            if cut:
                proc.kill()
            elif proc.wait(timeout=30) != 0:
                return None
    return out[:TRANSCRIPT_EVENT_MAX], cut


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
    pass


@dataclass(frozen=True)
class ModelRoute:
    """One model provider block. It never carries a secret: keys come from the
    environment or OpenShell providers, never from the profile file."""

    provider_id: str
    model: str
    provider: dict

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


def render(values: dict[str, str]) -> dict:
    """Parse the template, then replace whole-string `${NAME}` values."""
    missing = [k for k in PLACEHOLDERS if k not in values]
    if missing:
        raise ProfileError(f"missing template values: {', '.join(missing)}")
    extra = sorted(set(values) - set(PLACEHOLDERS))
    if extra:
        raise ProfileError(f"unknown template values: {', '.join(extra)}")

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
    shell = cfg["plugins"]["entries"]["openshell"]["config"]
    if shell.get("autoProviders") is not False:
        raise ProfileError("autoProviders must be false")
    # OpenClaw bundles about 30 skills (browser, github, notion and more). An empty
    # allowlist turns every bundled skill off; workspace skills are unaffected.
    if (cfg.get("skills") or {}).get("allowBundled") != []:
        raise ProfileError("bundled skills must be off: set skills.allowBundled to []")
    # Plugin skills load with their plugin, so plugins whose tools are denied stay off.
    entries = cfg["plugins"]["entries"]
    for plugin in OFF_PLUGINS:
        if entries.get(plugin) != {"enabled": False}:
            raise ProfileError(f"plugin {plugin} must be off (its skills reach the prompt)")


@dataclass
class HelperProfile:
    gateway: Gateway
    model: ModelRoute
    image: str
    base_policy: Path
    name: str = "helpers"
    extensions: Path = EXTENSIONS
    openclaw: Path = OPENCLAW
    dir: Path | None = field(default=None, init=False)

    def env(self) -> dict[str, str]:
        return self.gateway.env()

    def build(self) -> Path:
        if self.dir is not None:
            raise ProfileError("profile already built")
        if not self.openclaw.exists():
            raise ProfileError(f"missing {self.openclaw}; install OpenClaw")
        if not (self.extensions / "openshell").is_dir():
            raise ProfileError(f"missing the OpenShell plugin under {self.extensions}")
        env = self.env()
        home = Path(env["HOME"])

        wrap = home / "openshell-wrap.sh"
        wrap.write_text(
            "#!/bin/sh\n"
            f"export HOME={shlex.quote(str(home))} OPENSHELL_TELEMETRY_ENABLED=false "
            f"OPENSHELL_LOCAL_TLS_DIR={shlex.quote(env['OPENSHELL_LOCAL_TLS_DIR'])}\n"
            "unset OPENSHELL_GATEWAY OPENSHELL_GATEWAY_ENDPOINT\n"
            f'exec {shlex.quote(str(self.gateway.cli))} "$@"\n'
        )
        wrap.chmod(0o700)

        # The plugin requires a policy file owned by us, not writable by others,
        # not hardlinked, and outside every agent workspace.
        policies = home / "policies"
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
        cfg["models"] = {"providers": {self.model.provider_id: self.model.provider}}
        check(cfg)

        pdir = home / f".openclaw-{self.name}"
        pdir.mkdir(mode=0o700)
        shutil.copytree(self.extensions, pdir / "extensions", symlinks=True)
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

    def run(self, *args: str, timeout: float = 900.0) -> subprocess.CompletedProcess:
        if self.dir is None:
            raise ProfileError("build the profile first")
        return subprocess.run(
            [str(self.openclaw), "--profile", self.name, *args],
            env=self.env(),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    def agent_turn(self, session_key: str, message: str, timeout_s: int = 600):
        msg = self.dir.parent / f"msg-{abs(hash(session_key))}.txt"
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
        con = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
        try:
            rows = con.execute(
                "SELECT seq, created_at, message_role, event_json, event_zstd "
                "FROM transcript_events WHERE session_id = ? ORDER BY seq LIMIT ?",
                (session_id, TRANSCRIPT_EVENTS_MAX + 1),
            ).fetchall()
        finally:
            con.close()
        events: list[dict] = []
        for seq, created_at, role, text, packed in rows[:TRANSCRIPT_EVENTS_MAX]:
            # Tool output comes from inside the sandbox: never expand it without a bound.
            row = {"session_id": session_id, "seq": seq, "created_at": created_at}
            row["message_role"] = role
            if text is None and packed is not None:
                got = _unpack_capped(packed)
                if got is None:
                    events.append(row | {"event": None, "unpack_error": True})
                    continue
                data, cut = got
            else:
                data = (text or "").encode("utf-8", "replace")
                cut = len(data) > TRANSCRIPT_EVENT_MAX
                data = data[:TRANSCRIPT_EVENT_MAX]
            raw = data.decode("utf-8", "replace")
            if cut:
                # A cut event is never parsed as if it were whole.
                row |= {"event": raw, "truncated": True}
            else:
                try:
                    row["event"] = json.loads(raw) if raw else None
                except ValueError:
                    row["event"] = raw
            events.append(row)
        if len(rows) > TRANSCRIPT_EVENTS_MAX:
            events.append(
                {
                    "session_id": session_id,
                    "transcript_truncated": True,
                    "kept": TRANSCRIPT_EVENTS_MAX,
                }
            )
        return events

    def explain(self, session_key: str) -> dict:
        out = self.run("sandbox", "explain", "--session", session_key, "--json", timeout=120)
        if out.returncode != 0:
            raise ProfileError(f"sandbox explain failed (exit {out.returncode})")
        return json.loads(out.stdout)

    def sandboxes(self) -> dict[str, list[str]]:
        """Map each session key to every OpenShell runtime name OpenClaw's registry holds for it.

        `sandbox explain` does not name the runtime; the registry's sessionKey is the
        session key plus a workspace suffix. Every record is kept, so a caller can
        check that a session has exactly one sandbox.
        """
        out = self.run("sandbox", "list", "--json", timeout=120)
        if out.returncode != 0:
            raise ProfileError(f"sandbox list failed (exit {out.returncode})")
        found: dict[str, list[str]] = {}
        for c in json.loads(out.stdout).get("containers", []):
            if c.get("backendId") != "openshell":
                continue
            key = str(c.get("sessionKey", "")).split(":workspace:")[0]
            names = found.setdefault(key, [])
            if str(c["containerName"]) not in names:
                names.append(str(c["containerName"]))
        return found
