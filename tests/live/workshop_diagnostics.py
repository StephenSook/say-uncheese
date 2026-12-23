"""Keep selected logs from the keyless CI visit in its single evidence file."""

import logging
import os
import re
import time
import traceback
from contextlib import contextmanager
from pathlib import Path

from services.broker.gateway import Gateway
from services.broker.openclaw_profile import HelperProfile
from services.workshop import service
from services.workshop.live import LiveEnvironment
from tests.live.gateway_fixture import REPO, evidence


def _scrub(text):
    for name in ("PICTURE_ADMIN_TOKEN", "SAY_UNCHEESE_SESSION_KEY"):
        if value := os.environ.get(name):
            text = text.replace(value, "[redacted]")
    return re.sub(r"(?i)bearer\s+[^\s\",]+", "Bearer [redacted]", text)


def _collect(logs, root, patterns, prefix="", *, since=0):
    # Never copy the profile, ledger, TLS files or pictures. Bound each log tail.
    for pattern in patterns:
        for path in root.glob(pattern):
            name = prefix + str(path.relative_to(root))
            try:
                if not path.is_file() or path.resolve() != path.absolute():
                    continue
                if path.stat().st_mtime < since:
                    continue
                with path.open("rb") as stream:
                    start = max(0, path.stat().st_size - 512 * 1024)
                    stream.seek(start)
                    tail = stream.read().decode(errors="replace")
                logs[name] = ("[truncated]\n" if start else "") + _scrub(tail)
            except (OSError, RuntimeError) as exc:
                logs[name] = f"Could not read log ({type(exc).__name__})"


def _observe_commands(monkeypatch, logs):
    # Keep the first list. Cleanup asks again and can get a different answer.
    run = HelperProfile.run
    execute = Gateway.exec

    def save(name, out):
        text = f"exit {out.returncode}\nstdout: {out.stdout}\nstderr: {out.stderr}"
        logs.setdefault(name, _scrub(text))

    def profile_run(profile, *args, **kwargs):
        out = run(profile, *args, **kwargs)
        if args[:2] == ("sandbox", "list"):
            save(f"openclaw/{profile.name}/sandbox-list.log", out)
        return out

    def gateway_exec(gateway, name, *cmd, **kwargs):
        out = execute(gateway, name, *cmd, **kwargs)
        if cmd == ("uname", "-n"):
            save("gateway/uname.log", out)
        return out

    monkeypatch.setattr(HelperProfile, "run", profile_run)
    monkeypatch.setattr(Gateway, "exec", gateway_exec)


@contextmanager
def visit_evidence(monkeypatch, caplog, root=REPO / "evidence/openshell-live"):
    failure = {}
    with evidence("test_live_workshop", root, failure=failure) as record:
        if os.environ.get("CI") != "true" or os.environ.get("SAY_UNCHEESE_MODEL_ROUTE") != "ollama":
            yield record
            return

        started = time.time()
        logs = {}
        _observe_commands(monkeypatch, logs)
        caplog.set_level(logging.INFO, logger="services.workshop")
        label = service._failure
        teardown = LiveEnvironment.teardown

        def capture_error(exc):
            # The worker catches this exception. The visitor only sees the failed state.
            summary = label(exc)
            chain = "".join(traceback.format_exception(exc, limit=0))
            failure["error"] = _scrub(f"{summary}\n{chain.strip()}")
            return summary

        def capture_logs(env):
            # A failed boot can tear down the profiles before the visitor sees any events.
            for helper, profile in env.profiles.items():
                if profile.dir:
                    _collect(
                        logs,
                        profile.dir,
                        ("logs/*.log", "gateway.log", "tool-calls.jsonl"),
                        f"openclaw/{helper}/",
                    )
            try:
                return teardown(env)
            finally:
                # Gateway.stop copies these files just before it removes the private home.
                _collect(
                    logs,
                    env.root,
                    (
                        "gateway/gateway.log",
                        "gateway/guard.log",
                        "tool-calls/*.jsonl",
                        "attempts/*/turn-*.json",
                        "attempts/*/sandbox-logs.txt",
                        "attempts/*/model-requests.jsonl",
                        "model-requests.jsonl",
                        "takeback/events.jsonl",
                    ),
                )

        monkeypatch.setattr(service, "_failure", capture_error)
        monkeypatch.setattr(LiveEnvironment, "teardown", capture_logs)
        try:
            yield record
        except BaseException:
            # The local CLI may also write a dated log outside the profile.
            if os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted":
                _collect(logs, Path("/tmp"), ("openclaw*/openclaw-*.log",), since=started)
            logs["workshop.log"] = _scrub(
                "\n".join(
                    f"{row.created:.3f} {row.levelname} {row.name} {row.getMessage()}"
                    for row in caplog.records
                    if row.name.startswith("services.workshop.")
                )
            )
            failure["logs"] = logs
            raise
