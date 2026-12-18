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
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from http.client import HTTPException
from pathlib import Path
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPErrorProcessor, Request, build_opener

NETWORK_ERRORS = (OSError, HTTPException, ValueError, OverflowError, RecursionError)
POLICY = "http://policy.local"
# Field names may also occur inside a header, query, JSON value or intent.
PRIVATE = re.compile(
    r"(?i)(?<![a-z0-9])(?:x[-_])?(?:(?:review|access|auth|refresh|id|api|session|approval|human)"
    r"[-_ ]?)?(?:token|approval(?:[-_]?(?:id|status))?|approved(?:[-_]?by)?|approver?|"
    r"attestation|authorization|cookie|bearer|"
    r"api[-_ ]?key|review[-_ ]?id|check-chunk|chunk[-_ ]?id|policy[-_ ]?reloaded)"
    r"(?![a-z0-9])"
)


class Refused(Exception):
    """Local validation failed before any request."""


class PolicyError(Exception):
    """A safe message for the caller."""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally echoes invalid values, including stray header arguments.
        if message.startswith("the following arguments are required:"):
            raise Refused(message)
        if message.startswith("argument --"):
            raise Refused(message.split(":", 1)[0] + " needs a valid value")
        raise Refused("use one endpoint and only the options in SKILL.md")


def http_url(value):
    try:
        url = urlsplit(value)
        if (
            value.isascii()
            and not re.search(r"[\s\x00-\x1f\x7f#\\]", value)
            and url.scheme in ("http", "https")
            and url.hostname
            and url.username is None
            and url.port != 0
            and not url.netloc.endswith(":")
        ):
            return url
    except ValueError:
        pass
    raise Refused("--retry-url must be an HTTP(S) URL without credentials or fragment")


def target(url):
    port = url.port or (443 if url.scheme == "https" else 80)
    return url.hostname, port, url.path or "/"


def check_inputs(args, options):
    seen = set()
    previous = None
    for arg in args:
        flag, _, value = arg.partition("=")
        option = arg.startswith("--")
        field = flag if option else previous
        previous = flag if option else None
        if option and flag in options and flag != "--header":
            if flag in seen:
                raise Refused(f"supply only one {flag} value")
            seen.add(flag)
        # A directory name is not a field. Still check assignments inside filenames.
        if field in {"--log-file", "--rules-file", "--binary"}:
            path = value if option else arg
            if not re.search(r"[:=\s]", unquote(path)):
                continue
        match = PRIVATE.search(unquote(arg))
        if match:
            raise Refused(f"remove {match[0]} from the request. Leave review to the human")
        if flag == "--policy-base":
            raise Refused("remove --policy-base. Use policy.local")
        if flag in {"--endpoint", "--endpoints"}:
            raise Refused(f"replace {flag} with one --host, --port and --path")


def worker(path):
    fix = "--binary must name one existing executable by absolute path"
    if not path or not os.path.isabs(path):
        raise Refused(fix)
    try:
        resolved = os.path.realpath(path, strict=True)
    except (OSError, ValueError):
        raise Refused(fix) from None
    if (
        re.search(r"[*?{}\[\]\x00-\x1f]", path + resolved)
        or not os.path.isfile(resolved)
        or not os.access(resolved, os.X_OK)
    ):
        raise Refused(fix)
    return resolved


def arguments():
    parser = Parser(description=__doc__, allow_abbrev=False, add_help=False)
    options = {
        "--host": {"required": True},
        "--method": {"required": True},
        "--path": {"required": True},
        "--intent": {"default": ""},
        "--port": {"type": int, "default": 443},
        "--wait": {"type": int, "default": 300},
        "--binary": {},
        "--retry-url": {},
        "--header": {"action": "append", "default": []},
        "--log-file": {"type": Path},
        "--rules-file": {"type": Path},
        "--check-drafts": {"action": "store_true"},
    }
    check_inputs(sys.argv[1:], options)
    for flag, settings in options.items():
        parser.add_argument(flag, **settings)
    a = parser.parse_args()
    if not a.host.isascii():
        raise Refused("--host must be an ASCII DNS name")
    a.host = a.host.lower()
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    if (
        len(a.host) > 253
        or not all(re.fullmatch(label, x) for x in a.host.split("."))
        or re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)(?:\.(?:0x[0-9a-f]+|[0-9]+))*", a.host)
        or a.host
        in {
            "policy.local",
            "metadata",
            "metadata.google.internal",
            "metadata.goog",
            "instance-data",
            "instance-data.ec2.internal",
        }
    ):
        raise Refused("--host must be one public DNS name without wildcards or IPs")
    if not 1 <= a.port <= 65535:
        raise Refused("--port must be 1-65535")
    if a.method != "GET":
        raise Refused("--method must be GET")
    if (
        not re.fullmatch(r"/[a-zA-Z0-9/_.~+-]*", a.path)
        or "//" in a.path
        or {".", ".."}.intersection(a.path.split("/"))
    ):
        raise Refused("--path must be one literal /path without patterns, query or dot segments")
    if not a.check_drafts or a.binary is not None:
        a.binary = worker(a.binary)
    if a.check_drafts:
        if not a.rules_file or a.retry_url:
            raise Refused("--check-drafts needs --rules-file without --retry-url")
    else:
        if not a.intent.strip() or not a.intent.isprintable():
            raise Refused("--intent must explain the task on one line")
    if a.wait < 0:
        raise Refused("--wait must be nonnegative")
    if a.retry_url is not None:
        url = http_url(a.retry_url)
        if target(url) != (a.host, a.port, a.path):
            raise Refused("--retry-url must match host, port and path")
    a.headers = {"user-agent": "openshell-request-access/1"}
    for item in a.header:
        key, colon, value = item.partition(":")
        if (
            not colon
            or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", key)
            or key.lower()
            in {
                "host",
                "content-length",
                "transfer-encoding",
                "proxy-authorization",
                "x-http-method-override",
                "x-method-override",
                "x-http-method",
                "connection",
            }
            or not re.fullmatch(r"[ -~]+", value)
            or not value.strip()
        ):
            raise Refused("--header needs K: V without routing, framing or control characters")
        a.headers[key.lower()] = value.strip()
    return a


def proposal(a):
    binary = worker(a.binary)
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
        "intent_summary": a.intent.strip(),
        "operations": [{"addRule": {"ruleName": name, "rule": rule}}],
    }


class SingleResponse(HTTPErrorProcessor):
    # Keep urllib's sandbox proxy support, but never follow redirects or retry.
    def http_response(self, request, response):
        return response

    https_response = http_response


class Policy:
    def __init__(self):
        self.open = build_opener(SingleResponse).open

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


def wait(policy, chunk, seconds):
    deadline = time.monotonic() + seconds
    reload_check = False
    while reload_check or time.monotonic() < deadline:
        hold = 30 if reload_check else max(1, min(300, math.ceil(deadline - time.monotonic())))
        start = time.monotonic()
        state = policy.call(f"/v1/proposals/{chunk}/wait?timeout={hold}", timeout=hold + 10)
        if state.get("chunk_id") != chunk:
            raise PolicyError("unexpected chunk id")
        status = state.get("status")
        if status == "rejected":
            return "DENIED"
        if status == "approved":
            if state.get("policy_reloaded") is True:
                return state
            if state.get("policy_reloaded") is False and not reload_check:
                reload_check = True
                continue
            raise PolicyError(f"policy not reloaded chunk={chunk}")
        if reload_check or status != "pending" or state.get("timed_out") is not True:
            raise PolicyError("invalid wait response")
        # Avoid a tight loop if a proxy returns a timeout immediately.
        time.sleep(max(0, min(start + 0.25, deadline) - time.monotonic()))
    return "TIMEOUT"


def event_time(line):
    """Exported sandbox logs use bracketed epoch seconds. Shorthand uses UTC."""
    match = re.match(r"^\[(\d+(?:\.\d+)?)\]", line)
    if match:
        return float(match[1])
    try:
        stamp = datetime.fromisoformat(line.partition(" ")[0])
        if stamp.tzinfo:
            return stamp.timestamp()
    except (ValueError, OverflowError, OSError):
        pass
    return None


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


def reload_fence(lines, chunk, candidate, observed):
    """Bind CONFIG:LOADED to this candidate, or to this chunk's approval."""
    approved = False
    fence = None
    for line in lines:
        if "CONFIG:APPROVED " in line:
            approved = f"[chunk_id:{chunk}]" in line or f"chunk:{chunk} " in line
            if approved:
                fence = None
        if approved and "CONFIG:LOADED " in line:
            matches = (
                not candidate
                or f"[policy_hash:{candidate}]" in line
                or f"[hash:{candidate}]" in line
            )
            if matches and (stamp := event_time(line)) is not None:
                fence = stamp
            approved = False
    # The denial endpoint omits CONFIG events. The local /wait acknowledgement
    # is a conservative, later boundary when the matching log has rotated out.
    return fence if fence is not None else observed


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
                    and a.binary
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


def http_event(line, a, verdict):
    if "HTTP:GET " not in line:
        return False
    match = re.search(rf" {verdict} GET (https?://\S+)", line)
    try:
        return bool(match and target(urlsplit(match[1])) == (a.host, a.port, a.path))
    except ValueError:
        return False


def denial(policy, a, fence, lines):
    try:
        events = policy.call("/v1/denials?last=10").get("denials")
        if not isinstance(events, list):
            raise PolicyError("invalid denial log")
    except (*NETWORK_ERRORS, PolicyError):
        print("Denial lookup failed")
        events = []
    destination = re.compile(rf"-> {re.escape(a.host)}:{a.port}(?=/|\s|$)", re.IGNORECASE)
    newest = fence
    match = None
    for line in events + lines:
        if not isinstance(line, str) or " DENIED " not in line:
            continue
        stamp = event_time(line)
        if stamp is None or stamp <= newest:
            continue
        if http_event(line, a, "DENIED") or ("NET:" in line and destination.search(line)):
            newest = stamp
            match = line
    for line in lines:
        if (event_time(line) or 0) > newest and http_event(line, a, "ALLOWED"):
            return "UPSTREAM"
    if match:
        print(f"denial_time={newest}")
        actor = re.search(r"DENIED (/.+?)\(\d+\) ->", match)
        if actor and actor[1] != a.binary:
            print("Binary hint: the denied process differs from --binary.")
        return "OPENSHELL"
    return "UNKNOWN"


def retry(policy, a, chunk, decision, observed):
    request = Request(a.retry_url, headers=a.headers, method="GET")
    connect = False
    try:
        # Close immediately, including for redirects and errors. Only the worker reads the image.
        with policy.open(request, timeout=30) as response:
            status = response.status
        print(f"retry_status={status}")
        if 200 <= status < 300:
            return "APPROVED_LIVE"
    except NETWORK_ERRORS as exc:
        error = getattr(exc, "reason", exc)
        detail = type(error).__name__
        if isinstance(error, OSError) and error.errno:
            detail += f" errno={error.errno}"
        print("Retry failed", detail)
        connect = bool(
            re.search(
                r"(?i)^(?:Tunnel connection failed: 403\b|CONNECT (?:denied|403)\b)", str(error)
            )
        )
    log = a.log_file or Path(f"/var/log/openshell.{datetime.now(UTC):%Y-%m-%d}.log")
    try:
        lines = read_tail(log).splitlines()
    except (OSError, ValueError):
        lines = []
    fence = reload_fence(lines, chunk, decision.get("candidate_effective_policy_hash"), observed)
    source = denial(policy, a, fence, lines)
    if connect:
        print("CONNECT denied")
        source = "OPENSHELL"
    print(f"source={source}")
    for line in lines:
        if (
            re.search(r"Flushed denial analysis to gateway proposals=[1-9]\d*\b", line)
            and (event_time(line) or 0) > fence
        ):
            print("OpenShell draft signal after reload. Check the scope before review.")
            break
    return "ERROR"


def check_after_submission(a, chunk):
    if not a.rules_file:
        return False
    try:
        return broader_draft(a, chunk)
    except Refused:
        raise PolicyError("refresh --rules-file and check drafts offline") from None


def run(a):
    if a.rules_file:
        broad = broader_draft(a)
        if a.check_drafts:
            return "REFUSED_DRAFT" if broad else "CHECKED"
        if broad:
            raise Refused("--rules-file shows a broader draft. Ask a human to reject it")
    data = json.dumps(proposal(a)).encode()
    if len(data) > 65536:
        raise Refused("shorten --intent or --path. The proposal exceeds 64 KiB")
    policy = Policy()
    reply = policy.call("/v1/proposals", data)
    reasons = reply.get("rejection_reasons", [])
    if isinstance(reasons, list) and reasons:
        return "DENIED"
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
    if not a.wait:
        return "REQUESTED"
    decision = wait(policy, chunk, a.wait)
    if isinstance(decision, str):
        return decision
    observed = time.time()
    if check_after_submission(a, chunk):
        return "REFUSED_DRAFT"
    if not a.retry_url:
        return "APPROVED_LIVE"
    result = retry(policy, a, chunk, decision, observed)
    if check_after_submission(a, chunk):
        return "REFUSED_DRAFT"
    return result


def main():
    try:
        result = run(arguments())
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
    return 0 if result in {"APPROVED_LIVE", "CHECKED"} else 1


if __name__ == "__main__":
    sys.exit(main())
