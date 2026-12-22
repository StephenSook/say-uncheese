"""One private OpenClaw gateway per active owner channel. No CLI output is evidence."""

import fcntl
import json
import os
import re
import secrets
import stat
import subprocess
from pathlib import Path
from threading import Lock

from services.broker import gateway
from services.broker.openclaw_profile import TEMPLATE, HelperProfile, install_plugin
from services.broker.takeback import _write_private

_CREDENTIALS = Path("/etc/say-uncheese/telegram")
_REASONS = {"wrong_target", "invalid_media", "withdrawn", "superseded", "unavailable"}


def _credential(path):
    if not path.is_absolute() or "${" in str(path):
        raise ValueError
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    stream = os.fdopen(fd, "rb")
    info = os.fstat(fd)
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_nlink != 1
        or not info.st_size
        or stat.S_IMODE(info.st_mode) not in (0o400, 0o600)
    ):
        stream.close()
        raise ValueError
    return stream


def _profile(helper, directory, token, owner):
    # Local helper commands and the gateway cannot both own a profile's CLI lease.
    # Share the first helper's withdrawal and session files, never its workspace.
    first = helper.directory(directory.parent)
    config = dict(
        state_file=str(first / "withdrawn.json"),
        session_file=str(first / "session.json"),
        record_file=str(directory / "tool-calls.jsonl"),
        session_salt=helper.session_salt,
        owner_id=owner,
    )
    block = TEMPLATE.with_name("channel.tmpl").read_text()
    block = block.replace('"${TOKEN_FILE}"', json.dumps(str(token))).replace("${OWNER_ID}", owner)
    cfg = {
        "gateway": {"mode": "local", "bind": "loopback", "port": 18795},
        "logging": {"level": "silent", "consoleLevel": "silent"},
        "agents": {"list": [{"id": "main", "default": True}]},
        "tools": {"deny": ["*"]},
        "skills": {"allowBundled": []},
        "plugins": {
            "allow": ["say-uncheese", "telegram"],
            # OpenClaw drops before_agent_reply from a non-bundled plugin without this.
            # Owner profile only: our hook answers every inbound message with fixed text.
            "entries": {
                "say-uncheese": {
                    "enabled": True,
                    "hooks": {"allowConversationAccess": True},
                    "config": config,
                }
            },
        },
        **json.loads(block),
    }
    install_plugin(directory / "extensions")
    _write_private(directory / "openclaw.json", json.dumps(cfg).encode())


def _objects(value):
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from _objects(item)
    elif isinstance(value, list):
        for item in value:
            yield from _objects(item)


def _plugin_sent(body, owner):
    # Measured on OpenClaw 2026.12.14 through the owner gateway: Telegram's own message id
    # and the owner's chat id in the payload, both returned by the Bot API send.
    payload = body.get("payload")
    return (
        isinstance(payload, dict)
        and body.get("kind", "send") == "send"
        and body.get("action") == "send"
        and body.get("channel") == "telegram"
        and body.get("handledBy") == "plugin"
        and "dryRun" in body
        and payload.get("ok") is True
        and payload.get("chatId") == owner
        and isinstance(payload.get("messageId"), str)
        and re.fullmatch(r"[0-9]{1,20}", payload["messageId"]) is not None
        and body.get("messageId") == payload["messageId"]
        and all("sendResult" not in obj and _clean(obj) for obj in _objects(body))
    )


def _clean(obj):
    # No object anywhere in a success body may say the send failed, was held or was a dry run.
    return (
        obj.get("ok") is not False
        and obj.get("error") is None
        and obj.get("dryRun", False) is False
        and obj.get("deliveryStatus") in (None, "sent")
        and obj.get("status") in (None, "ok")
        and obj.get("delivered", True) is True
        and "hookEffect" not in obj
        and "cancelReason" not in obj
    )


def _plugin_suppressed(body):
    payload = body.get("payload")
    return (
        isinstance(payload, dict)
        and body.get("kind", "send") == "send"
        and body.get("action") == "send"
        and body.get("channel") == "telegram"
        and body.get("handledBy") == "plugin"
        and "dryRun" in body
        and payload.get("status") == "suppressed"
    )


def _result(out, directory, owner):
    # Suppression need not expose hookEffect to the CLI. Prefer our private reason.
    failed = dict(state="send_failed", error="UnexpectedResult")
    try:
        reason = json.loads((directory / "cancel.json").read_bytes())
    except FileNotFoundError:
        reason = None
    except ValueError:
        return failed
    if isinstance(reason, str) and reason in _REASONS:
        return dict(state="send_cancelled", reason=reason)
    if out.returncode:
        return dict(state="send_failed", error="CalledProcessError")
    try:
        body = json.loads(out.stdout)
    except (TypeError, ValueError):
        return failed
    if not isinstance(body, dict) or any("partialDelivery" in obj for obj in _objects(body)):
        return failed
    results = [body[key] for key in ("payload", "sendResult") if key in body]
    if not results or any(
        not isinstance(obj, dict)
        or ("dryRun" in obj and obj["dryRun"] is not False)
        or obj.get("ok") is False
        or obj.get("error") is not None
        for obj in [body, *results]
    ):
        return failed
    if _plugin_suppressed(body):
        # Our hook writes its reason before cancelling. Without it, say only that.
        return dict(state="send_cancelled", reason="unavailable")
    if all(obj.get("deliveryStatus") == "suppressed" for obj in results):
        result = results[0]
        effect = result.get("hookEffect")
        reason = effect.get("cancelReason") if isinstance(effect, dict) else None
        if reason is None:
            reason = result.get("cancelReason")
        if not isinstance(reason, str) or reason not in _REASONS:
            reason = "unavailable"
        return dict(state="send_cancelled", reason=reason)
    if all(
        "deliveryStatus" not in obj
        and obj.get("status") == "delivery_queued"
        and obj.get("delivered") is False
        for obj in results
    ):
        return dict(state="transport_queued")
    # message-action-runner-cy9NT6gK.mjs checks the core sendResult, not payload alone.
    if (
        body.get("kind") == "send"
        and body.get("channel") == "telegram"
        and body.get("action") == "send"
        and body.get("handledBy") == "core"
        and "sendResult" in body
        and all(obj.get("deliveryStatus") == "sent" for obj in results)
        and all(obj.get("status") in (None, "ok") for obj in [body, *results])
        and all(_clean(obj) for obj in _objects(body))
    ):
        return dict(state="transport_accepted", delivery_unconfirmed=True)
    if _plugin_sent(body, owner):
        return dict(state="transport_accepted", delivery_unconfirmed=True)
    return failed


class OwnerChannel:
    def __init__(self, helper: HelperProfile):
        self.status = None
        self._proc = None
        self._directory = None
        self._once = Lock()
        reason = "invalid_token"
        try:
            token = Path(
                os.environ.get("SAY_UNCHEESE_TELEGRAM_TOKEN_FILE")
                or _CREDENTIALS / "telegram-bot-token"
            )
            owner = Path(
                os.environ.get("SAY_UNCHEESE_TELEGRAM_OWNER_FILE")
                or _CREDENTIALS / "telegram-owner-id"
            )
            # Open for permission and inode checks only. Only OpenClaw reads token bytes.
            with _credential(token) as bot:
                reason = "invalid_owner"
                with _credential(owner) as account:
                    if os.path.sameopenfile(bot.fileno(), account.fileno()):
                        raise ValueError
                    raw = account.read(21)
                    if not re.fullmatch(rb"[0-9]{1,20}", raw):
                        raise ValueError
                    self._owner = raw.decode("ascii")
            reason = "lock"
            path = gateway.STATE_ROOT / "say-uncheese-telegram.lock"
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            # Only the gateway keeps the descriptor. Its exit releases the lock,
            # even if the worker has not yet reached teardown. Never unlink the lock.
            with os.fdopen(fd, "wb"):
                info = os.fstat(fd)
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_uid != os.geteuid()
                    or info.st_nlink != 1
                ):
                    raise ValueError
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    self.status = dict(state="channel_busy")
                    return
                reason = "gateway"
                self._env = helper.gateway.env() | {
                    "OPENCLAW_GATEWAY_TOKEN": secrets.token_urlsafe(32)
                }
                directory = Path(self._env["HOME"]) / ".openclaw-owner"
                directory.mkdir(mode=0o700)
                self._directory = directory
                _profile(helper, self._directory, token, self._owner)
                self._command = [str(helper.openclaw), "--profile", "owner"]
                self._proc = subprocess.Popen(
                    [*self._command, "gateway"],
                    env=self._env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    pass_fds=(fd,),
                    start_new_session=True,
                )
        except Exception:
            self.close()
            self.status = dict(state="channel_off", reason=reason)

    @property
    def closed(self):
        return self._proc is None and self._directory is None

    def close(self):
        if self._proc is not None:
            gateway.Gateway._terminate(self._proc)
            self._proc = None
        # Stop the poller first. Let any running CLI finish using the profile
        # before removing it, so it cannot recreate files after cleanup.
        with self._once:
            if self._directory is not None:
                if self._directory.exists():
                    gateway._remove_tree(self._directory)
                self._directory = None

    def send(self, data: bytes) -> dict:
        with self._once:
            if self.status is None:
                try:
                    self.status = self._send(data)
                except Exception as exc:
                    self.status = dict(state="send_failed", error=type(exc).__name__)
            return self.status

    def _send(self, data):
        # The CLI can send directly if the gateway is down. Require our startup hook.
        proc = self._proc
        if proc is None or proc.poll() is not None or not (self._directory / "ready").is_file():
            return dict(state="send_failed", error="GatewayUnavailable")
        # The one local folder OpenClaw sends from when the read tool is denied.
        card = self._directory / "media/outbound/first.png"
        _write_private(card, data)
        # HelperProfile.run retries lease refusals. This operation must never retry.
        out = subprocess.run(
            [
                *self._command,
                "message",
                "send",
                "--channel",
                "telegram",
                "--target",
                self._owner,
                "--media",
                str(card),
                "--message",
                "Here is your card.",
                "--json",
            ],
            env=self._env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30,
            check=False,
        )
        return _result(out, self._directory, self._owner)
