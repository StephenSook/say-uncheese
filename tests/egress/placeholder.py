"""Run inside the sandbox. Only status codes, booleans and a try count leave this process."""

import hashlib
import http.client
import json
import os
import re
import socket
import sys
import time
from contextlib import closing


def safe_environment(env, digest):
    value = env.get("PICTURE_READ_KEY", "")
    if not re.fullmatch(r"openshell:resolve:env:(?:v[1-9][0-9]*_)?PICTURE_READ_KEY", value):
        return False
    # The key is 32 lower-case hex characters. Check overlapping windows too,
    # in case another variable contains it inside a longer hex string.
    return not any(
        hashlib.sha256(candidate.encode()).hexdigest() == digest
        for pair in env.items()
        for field in pair
        for candidate in re.findall(r"(?=([0-9a-f]{32}))", field)
    )


def wait_for_name(host, tries=20, pause=0.5):
    """Return the try on which an allowed name first resolved.

    `provider attach --wait` can return a moment before the sandbox enforces the reloaded
    policy. Until then the sandbox refuses the name (OCSF Network Activity Denied) and the
    lookup fails. Wait for it, bounded at 10 s, so the test still fails if it never comes.
    """
    for attempt in range(1, tries + 1):
        try:
            socket.getaddrinfo(host, None)
            return attempt
        except socket.gaierror:
            if attempt == tries:
                raise
            time.sleep(pause)


def get(host, port, path, value):
    headers = {"Authorization": f"Bearer {value}"} if value else {}
    with closing(http.client.HTTPConnection(host, port, timeout=6)) as conn:
        conn.request("GET", path, headers=headers)
        response = conn.getresponse()
        body = response.read()
        reason = json.loads(body).get("error") if response.status == 403 else None
        return response.status, reason == "credential_endpoint_mismatch"


def main(host, port, path, digest):
    safe = safe_environment(os.environ, digest)
    result = {"safe": safe}
    if safe:
        result["control_tries"] = wait_for_name("other.test")
        result["control"], _ = get("other.test", port, path, None)
        if result["control"] == 200:
            value = os.environ["PICTURE_READ_KEY"]
            result["picture"], _ = get(host, port, path, value)
            result["other"], result["mismatch"] = get("other.test", port, path, value)
    print(json.dumps(result))


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4])
