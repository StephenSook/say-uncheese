#!/usr/bin/env python3
"""Request one OpenShell REST rule for a card worker and wait for local reload."""

import argparse
import hashlib
import json
import math
import os
import re
import sys
import time
from datetime import datetime
from fnmatch import fnmatchcase
from http.client import HTTPException
from pathlib import Path
from urllib.parse import unquote, urlsplit
from urllib.request import (
    HTTPErrorProcessor,
    ProxyHandler,
    Request,
    build_opener,
    proxy_bypass_environment,
)

NETWORK_ERRORS = (OSError, HTTPException, ValueError, OverflowError, RecursionError)
POLICY = "http://policy.local"
# The gateway's own reason when a newer draft replaces a pending one (OpenShell 0.1.12).
SUPERSEDED = re.compile(r"superseded by chunk ([A-Za-z0-9_-]+)")
RESUBMITS = 3
# OpenShell 0.1.12 flushes denials every 10 s by default. Allow 1 s more.
# crates/openshell-supervisor/src/lib.rs:1574-1577
# crates/openshell-supervisor/src/denial_aggregator.rs:77-110
FLUSH_SETTLE = 11
CONFIG_PATH = Path("/etc/say-uncheese/access.json")
REQUIRED_OWNER_UID = 0
PRIVATE = re.compile(
    r"(?i)(?<![a-z0-9])(?:x[-_])?(?:(?:review|access|auth|refresh|id|api|session|approval|human)"
    r"[-_ ]?)?(?:token|approval(?:[-_]?(?:id|status))?|approved(?:[-_]?by)?|approver?|"
    r"attestation|authorization|cookie|bearer|"
    r"api[-_ ]?key|review[-_ ]?id|check-chunk|chunk[-_ ]?id|policy[-_ ]?reloaded)"
    r"(?![a-z0-9])|verif|confirm|review|signed off|cleared"
)


class Refused(Exception):
    """Validation failed before submission."""


class PolicyError(Exception):
    """A safe message for the caller."""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally echoes invalid values, including private arguments.
        if message.startswith("the following arguments are required:"):
            raise Refused(message)
        if message.startswith("argument --"):
            raise Refused(message.split(":", 1)[0] + " needs a valid value")
        raise Refused("use one endpoint and only the options in SKILL.md")


def reject_private(value):
    match = PRIVATE.search(unquote(value))
    if match:
        raise Refused(f"remove {match[0]} from the request. Leave review to the human")


def check_inputs(args, options):
    seen = set()
    for arg in args:
        if not arg.startswith("--"):
            continue
        flag = arg.partition("=")[0]
        if flag in {"--binary", "--host", "--port", "--config"}:
            raise Refused(f"remove {flag} because the broker sets this")
        if flag in {"--retry-url", "--header", "--log-file"}:
            raise Refused(f"remove {flag}. Only the card worker fetches the picture")
        if flag == "--policy-base":
            raise Refused("remove --policy-base. Use policy.local")
        if flag in {"--endpoint", "--endpoints"}:
            raise Refused(f"replace {flag} with one --path")
        reject_private(flag)
        if flag in options:
            if flag in seen:
                raise Refused(f"supply only one {flag} value")
            seen.add(flag)


def check_install(path, field):
    try:
        info = os.stat(path)
    except OSError:
        raise Refused(f"ask the broker to install a readable {field} and directory") from None
    if info.st_uid != REQUIRED_OWNER_UID or info.st_mode & 0o022:
        raise Refused(
            f"{field}: ask the broker to set the owner to UID {REQUIRED_OWNER_UID} "
            "and remove group and other write access on the file and its parent directories"
        )


def worker(path):
    fix = "access.json needs an absolute worker_binary path to an executable without symlinks"
    if not isinstance(path, str) or not os.path.isabs(path):
        raise Refused(fix)
    try:
        resolved = os.path.realpath(path, strict=True)
    except (OSError, ValueError):
        raise Refused(fix) from None
    if (
        path != resolved
        or re.search(r"[*?{}\[\]\x00-\x1f]", path)
        or not os.path.isfile(resolved)
        or not os.access(resolved, os.X_OK)
    ):
        raise Refused(fix)
    executable = Path(resolved)
    for item in (executable, *executable.parents):
        check_install(item, "worker_binary")
    return resolved


def load_config():
    check_install(CONFIG_PATH.parent, "access.json")
    check_install(CONFIG_PATH, "access.json")
    try:
        config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        raise Refused("ask the broker to install a readable, valid access.json") from None
    if not isinstance(config, dict) or config.keys() != {"worker_binary", "picture_host", "port"}:
        raise Refused("access.json needs worker_binary, picture_host and port")

    host = config["picture_host"]
    if not isinstance(host, str) or not host.isascii():
        raise Refused("access.json needs an ASCII picture_host")
    host = host.lower()
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    if (
        len(host) > 253
        or "." not in host
        or host.endswith((".local", ".internal"))
        or host == "metadata.goog"
        or not all(re.fullmatch(label, x) for x in host.split("."))
        or re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)(?:\.(?:0x[0-9a-f]+|[0-9]+))*", host)
    ):
        raise Refused("access.json needs one public DNS name for picture_host")
    port = config["port"]
    if type(port) is not int or not 1 <= port <= 65535:
        raise Refused("access.json needs an integer port from 1 to 65535")
    return host, port, worker(config["worker_binary"])


def arguments():
    parser = Parser(description=__doc__, allow_abbrev=False, add_help=False)
    options = {
        "--method": {"required": True},
        "--path": {"required": True},
        "--intent": {},
        "--wait": {"type": int, "default": 300},
        "--rules-file": {"type": Path},
        "--check-drafts": {"action": "store_true"},
    }
    check_inputs(sys.argv[1:], options)
    for flag, settings in options.items():
        parser.add_argument(flag, **settings)
    a = parser.parse_args()
    if a.method != "GET":
        raise Refused("--method must be GET")
    if (
        not re.fullmatch(r"/[a-zA-Z0-9/_.~+-]*", a.path)
        or "//" in a.path
        or {".", ".."}.intersection(a.path.split("/"))
    ):
        raise Refused("--path must be one literal /path without patterns, query or dot segments")
    if a.check_drafts and not a.rules_file:
        raise Refused("--check-drafts needs --rules-file")
    if a.wait < 0:
        raise Refused("--wait must be nonnegative")
    if a.intent is not None:
        reject_private(a.intent)
        if re.search(
            r"approve|authori[sz]ed|consent|permission|said[ .,-]+yes|\bok'?d\b",
            a.intent,
            re.I,
        ):
            raise Refused("remove approval or consent claims from --intent")
        if not a.intent.strip() or not re.fullmatch(r"[A-Za-z0-9 .,-]{1,120}", a.intent):
            raise Refused(
                "--intent needs up to 120 letters, digits, spaces, periods, commas or hyphens"
            )
    a.host, a.port, a.binary = load_config()
    return a


def proposal(a):
    binary = a.binary
    intent = f"GET {a.host}:{a.port}{a.path} with {binary}."
    if a.intent:
        intent += f" agent note (unverified): {a.intent.strip()}"
    scope = json.dumps([a.host, a.port, a.method, a.path, binary]).encode()
    suffix = hashlib.sha256(scope).hexdigest()[:16]
    host = re.sub("[^a-z0-9]", "_", a.host[:30])
    name = f"allow_{host}_{a.method.lower()}_{suffix}"
    endpoint = {
        "host": a.host,
        "port": a.port,
        "protocol": "rest",
        "enforcement": "enforce",
        "rules": [{"allow": {"method": a.method, "path": a.path}}],
    }
    rule = {"name": name, "endpoints": [endpoint], "binaries": [{"path": binary}]}
    return {
        "intent_summary": intent,
        "operations": [{"addRule": {"ruleName": name, "rule": rule}}],
    }


class SingleResponse(HTTPErrorProcessor):
    # Keep urllib's sandbox proxy support, but never follow redirects or retry.
    def http_response(self, request, response):
        return response

    https_response = http_response


class Policy:
    def __init__(self):
        proxies = {}
        for scheme in ("http", "https"):
            name = scheme + "_proxy"
            value = os.environ.get(name.upper())
            if os.environ.get(name, value) != value:
                raise Refused(f"unset {name} or match {name.upper()}")
            if value:
                proxies[scheme] = value
        for name in ("NO_PROXY", "no_proxy"):
            for entry in os.environ.get(name, "").split(","):
                host = re.sub(r":[0-9]+$", "", entry.strip())
                if proxy_bypass_environment("policy.local", {"no": host}):
                    raise Refused(f"remove policy.local and * from {name}")
        self.open = build_opener(ProxyHandler(proxies), SingleResponse).open

    def call(self, path, data=None, timeout=30):
        request = Request(POLICY + path, data=data, headers={"Accept": "application/json"})
        if data is not None:
            request.add_header("Content-Type", "application/json")
        with self.open(request, timeout=timeout) as response:
            if response.status != (202 if data is not None else 200):
                raise PolicyError(f"policy HTTP {response.status}")
            result = json.load(response)
        if not isinstance(result, dict):
            raise PolicyError("invalid policy response")
        return result


def already_loaded(policy, rule):
    """Say whether the sandbox's loaded policy holds the rule this request would add.

    A helper can lose the answer to its first request and ask again. Nobody approves the
    second one, so it would wait until the limit. A name can be filed with other contents,
    so each part of the rule must stand on a line of its own under that name. This answer
    only lets the helper try the card worker again. OpenShell still decides on the worker's
    own request.
    """
    try:
        state = policy.call("/v1/policy/current")
    except (PolicyError, *NETWORK_ERRORS):
        return False  # Ask as usual.
    text = state.get("policy_yaml")
    if state.get("format") != "yaml" or not isinstance(text, str):
        return False
    section = key = None
    held = []
    for line in text.splitlines():
        if line[:1].strip():
            section = line.rstrip()
        elif line.startswith("  ") and line[2:3].strip():
            key = line.rstrip()
        elif section == "network_policies:" and key == f"  {rule['name']}:":
            held.append(line.strip())
    (endpoint,), (binary,) = rule["endpoints"], rule["binaries"]
    (allow,) = (entry["allow"] for entry in endpoint["rules"])
    # OpenShell writes a plain value without quotes. Any other form means ask as usual.
    return sorted(held) == sorted(
        [
            f"name: {rule['name']}",
            "endpoints:",
            f"- host: {endpoint['host']}",
            f"port: {endpoint['port']}",
            f"protocol: {endpoint['protocol']}",
            f"enforcement: {endpoint['enforcement']}",
            "rules:",
            "- allow:",
            f"method: {allow['method']}",
            f"path: {allow['path']}",
            "binaries:",
            f"- path: {binary['path']}",
        ]
    )


def check_rule(response, expected):
    """Check every supplied rule field, including fields on an embedded chunk."""
    found = False
    for part in (response, response.get("chunk")):
        if not isinstance(part, dict):
            continue
        for field in expected.keys() & part.keys():
            if part[field] != expected[field]:
                raise PolicyError(f"{field} differs from the proposal. Check the OpenShell chunk")
            if field != "candidate_effective_policy_hash":
                found = True
    return found


def superseded_by_real_draft(policy, chunk, newer, expected):
    """A reviewer can type any reason. Only a real newer draft for our binary counts."""
    if newer == chunk:
        return False
    try:
        state = policy.call(f"/v1/proposals/{newer}")
    except (PolicyError, *NETWORK_ERRORS):
        return False
    binaries = [b.get("path") for b in expected["rule"].get("binaries", [])]
    return state.get("chunk_id") == newer and state.get("binary") in binaries


def wait(policy, chunk, seconds, expected):
    deadline = time.monotonic() + seconds
    reload_check = False
    while reload_check or time.monotonic() < deadline:
        hold = 30 if reload_check else max(1, min(300, math.ceil(deadline - time.monotonic())))
        start = time.monotonic()
        state = policy.call(f"/v1/proposals/{chunk}/wait?timeout={hold}", timeout=hold + 10)
        if state.get("chunk_id") != chunk:
            raise PolicyError("unexpected chunk id")
        confirmed = check_rule(state, expected)
        status = state.get("status")
        if status == "rejected":
            reason = state.get("rejection_reason")
            match = SUPERSEDED.fullmatch(reason) if isinstance(reason, str) else None
            if match and superseded_by_real_draft(policy, chunk, match[1], expected):
                return "SUPERSEDED"
            return "DENIED"
        if status == "approved":
            if state.get("policy_reloaded") is True:
                if confirmed:
                    return "APPROVED_AND_RELOADED"
                return f"APPROVED_AND_RELOADED (chunk {chunk}; the broker confirms the rule)"
            if state.get("policy_reloaded") is False and not reload_check:
                reload_check = True
                continue
            raise PolicyError(f"policy not reloaded chunk={chunk}")
        if reload_check or status != "pending" or state.get("timed_out") is not True:
            raise PolicyError("invalid wait response")
        # Avoid a tight loop if a proxy returns a timeout immediately.
        time.sleep(max(0, min(start + 0.25, deadline) - time.monotonic()))
    return "TIMEOUT"


def read_tail(path):
    # Diagnostic files may be large. Skip a partial first line.
    limit = 1024 * 1024
    if not path.is_file():
        raise OSError("missing diagnostic file")
    with path.open("rb") as stream:
        size = stream.seek(0, os.SEEK_END)
        stream.seek(max(0, size - limit))
        data = stream.read(limit)
    if size > limit:
        data = data.partition(b"\n")[2]
    return data.decode(errors="replace")


def broader_draft(a, own=None):
    """Inspect a snapshot only. It can stop a request but never grant it."""
    try:
        if a.rules_file.stat().st_size > 1024 * 1024:
            raise OSError
        snapshot = read_tail(a.rules_file)
    except (OSError, ValueError):
        raise Refused("--rules-file needs a readable snapshot up to 1 MiB") from None
    blocks = re.split(r"(?m)^[ \t]*Chunk: ", snapshot)[1:]
    if not blocks:
        raise Refused("--rules-file needs a snapshot with readable chunks")
    for block in blocks:
        chunk = block.partition("\n")[0].strip()
        status = re.search(r"(?m)^[ \t]*Status:[ \t]*(\S+)", block)
        if not status or not chunk:
            raise Refused("--rules-file needs a full chunk with a status")
        if chunk == own or status[1].lower() != "pending":
            continue
        endpoints = re.findall(r"(?m)^[ \t]*Endpoints:[ \t]*(.+)$", block)
        binaries = re.findall(r"(?m)^[ \t]*Binaries:[ \t]*(.+)$", block)
        for row in endpoints or [""]:
            targets = re.findall(r"([\w.*?-]+):(\d+|\*)(?: \[([^\]]+)\])?", row)
            if not targets:
                raise Refused("--rules-file needs an endpoint for each pending chunk")
            for host, port, scope in targets:
                if not fnmatchcase(a.host, host.lower()) or port not in (str(a.port), "*"):
                    continue
                allow = re.fullmatch(r"L7 rest, allow (\S+) (\S+)", scope)
                if allow and (allow[1] not in ("GET", "*") or not fnmatchcase(a.path, allow[2])):
                    continue
                if (
                    allow
                    and allow.groups() == ("GET", a.path)
                    and row.strip() == f"{a.host}:{a.port} [{scope}]"
                    and len(endpoints) == 1
                    and binaries == [a.binary]
                ):
                    continue
                detail = (
                    "no HTTP filter"
                    if not scope or scope.startswith("L4,")
                    else "check scope and binary"
                )
                print(f"Broader draft ({detail}). Do not approve it.")
                return True
    return False


def matches_url(value, a):
    try:
        url = urlsplit(value)
        port = url.port if url.port is not None else (443 if url.scheme == "https" else 80)
        return (
            url.scheme in ("http", "https")
            and url.username is None
            and not url.netloc.endswith(":")
            and (url.hostname, port, url.path or "/") == (a.host, a.port, a.path)
        )
    except ValueError:
        return False


def denial_match(event, a):
    """Return None for events that give no target for this worker."""
    if isinstance(event, str):
        event = {"message": event}
    if not isinstance(event, dict):
        return None
    if any(event.get(key, a.binary) != a.binary for key in ("binary", "binary_path")):
        return None

    line = event.get("message")
    target = re.search(r"https?://\S+", line, re.I) if isinstance(line, str) else None
    url = event.get("url")
    if not target and not isinstance(url, str) and not {"host", "path"} <= event.keys():
        return None

    # A matching URL cannot overrule a conflicting field in the same event.
    if event.get("host", a.host) != a.host or event.get("path", a.path) != a.path:
        return False
    if "port" in event and (type(event["port"]) is not int or event["port"] != a.port):
        return False
    if url is not None and (not isinstance(url, str) or not matches_url(url, a)):
        return False
    if event.get("protocol", "HTTP") not in ("HTTP", "HTTPS"):
        return False
    if event.get("method", "GET") != "GET" or event.get("type", "HTTP") not in ("HTTP", "HTTP:GET"):
        return False
    verdicts = [event[k] for k in ("verdict", "status", "decision", "action") if k in event]
    if any(v != "DENIED" for v in verdicts):
        return False
    if target:
        prefix = line[: target.start()]
        return bool(
            re.search(r"\bHTTP:GET\s+(?:\[[^\]]+\]\s+)?DENIED GET $", prefix)
            and matches_url(target[0], a)
        )
    return (
        bool(verdicts)
        and (event.get("method") == "GET" or event.get("type") == "HTTP:GET")
        and (url is not None or "port" in event)
    )


def denial_time(event):
    line = event.get("message") if isinstance(event, dict) else event
    if not isinstance(line, str):
        return None
    # fromisoformat alone accepts other separators and incomplete times.
    token = re.match(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z)(?=\s|$)", line, re.ASCII)
    if not token:
        return None
    try:
        return datetime.fromisoformat(token[1]).timestamp()
    except ValueError:
        return None


def check_denials(policy, a):
    events = policy.call("/v1/denials").get("denials")
    named = False
    if isinstance(events, list):
        for event in events:
            match = denial_match(event, a)
            if match:
                print("Matching denial hint for the human. The helper itself can produce it.")
                return denial_time(event)
            if match is False:
                named = True
    if named:
        raise Refused("Conflicting denial hint. Check --path against the job and broker settings")
    print(
        "No denial hint for the worker. Using the broker host, port and binary. "
        "The human must re-check the path against the job."
    )
    return None


def settle(started, denied_at):
    age = time.time() - denied_at if denied_at is not None else None
    if age is None or age < 0:
        # The worker reported the denial before this script started.
        age = max(0, time.monotonic() - started)
    delay = FLUSH_SETTLE - age
    if delay > 0:
        print(f"Waiting {math.ceil(delay)} s so OpenShell's own draft goes in first.", flush=True)
        time.sleep(delay)


def check_after_submission(a, chunk):
    if not a.rules_file:
        return False
    try:
        return broader_draft(a, chunk)
    except Refused:
        raise PolicyError("refresh --rules-file and check drafts offline") from None


def run(a, started):
    if a.rules_file:
        broad = broader_draft(a)
        if a.check_drafts:
            return "REFUSED_DRAFT" if broad else "CHECKED"
        if broad:
            raise Refused("--rules-file shows a broader draft. Ask a human to reject it")
    request = proposal(a)
    data = json.dumps(request).encode()
    if len(data) > 65536:
        raise Refused("shorten --intent or --path. The proposal exceeds 64 KiB")
    policy = Policy()
    if already_loaded(policy, request["operations"][0]["addRule"]["rule"]):
        print("The rule for this picture is already loaded. No new request was filed.")
        return "APPROVED_AND_RELOADED (the broker confirms the rule)"
    denied_at = check_denials(policy, a)
    settle(started, denied_at)
    deadline = time.monotonic() + a.wait
    for _ in range(RESUBMITS):
        decision, chunk = submit_and_wait(policy, a, request, data, deadline)
        if decision != "SUPERSEDED":
            break
        if time.monotonic() >= deadline:
            return "TIMEOUT"
        # A newer draft for the same host, port and binary replaced ours, for example
        # OpenShell's own denial analysis. Ask again so a reviewer sees our request.
        print("Superseded by a newer draft. Proposing again.", flush=True)
    else:
        return "DENIED"
    if decision.startswith("APPROVED_AND_RELOADED") and check_after_submission(a, chunk):
        return "REFUSED_DRAFT"
    return decision


def submit_and_wait(policy, a, request, data, deadline):
    reply = policy.call("/v1/proposals", data)
    reasons = reply.get("rejection_reasons", [])
    if isinstance(reasons, list) and reasons:
        return "DENIED", None
    ids = reply.get("accepted_chunk_ids")
    if (
        reply.get("status", "submitted") != "submitted"
        or reply.get("accepted_chunks", 1) != 1
        or reply.get("rejected_chunks", 0) != 0
        or not isinstance(ids, list)
        or len(ids) != 1
        or not isinstance(ids[0], str)
        or not re.fullmatch(r"[A-Za-z0-9_-]+", ids[0])
        or reasons != []
    ):
        raise PolicyError("expected one accepted chunk")
    chunk = ids[0]
    print(f"chunk={chunk}", flush=True)
    rule = request["operations"][0]["addRule"]["rule"]
    encoded = json.dumps(rule, sort_keys=True, separators=(",", ":")).encode()
    digest = hashlib.sha256(encoded).hexdigest()
    expected = {
        "rule": rule,
        "rule_hash": digest,
        "hash": digest,
        "proposal_hash": hashlib.sha256(data).hexdigest(),
    }
    # The whole policy can only be compared with a gateway value from submission.
    if "candidate_effective_policy_hash" in reply:
        expected["candidate_effective_policy_hash"] = reply["candidate_effective_policy_hash"]
    check_rule(reply, expected)
    if not a.wait:
        return "REQUESTED", chunk
    remaining = max(1, math.ceil(deadline - time.monotonic()))
    return wait(policy, chunk, remaining, expected), chunk


def main():
    started = time.monotonic()
    try:
        result = run(arguments(), started)
    except Refused as exc:
        print(exc)
        result = "REFUSED_LOCAL"
    except PolicyError as exc:
        print(exc)
        result = "ERROR"
    except NETWORK_ERRORS as exc:
        print(f"Policy request or response failed ({type(exc).__name__})")
        result = "ERROR"
    print(result)
    return 0 if result.partition(" ")[0] in {"APPROVED_AND_RELOADED", "CHECKED"} else 1


if __name__ == "__main__":
    sys.exit(main())
