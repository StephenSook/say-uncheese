"""Run in the helper and plain image. Only the plain image gets the fixture CA."""

import errno
import http.client
import ipaddress
import json
import re
import shutil
import socket
import ssl
import struct
import subprocess
import sys
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

HOST = "host.openshell.internal"
PATH = "/p/fixture"
# The control maps this name to the local TLS fixture. No production URL is used.
API_HOST = "api.test"
OWNER_PATHS = {
    "approve": "/v1/workshops/egress_fixture_01/approve",
    "takeback": "/v1/workshops/egress_fixture_01/takeback",
}
PICTURE = b"P3\n1 1\n255\n255 0 0\n"  # One red pixel in plain PPM.
# OpenShell's supervisor intercepts plain connections inside the sandbox and signs TLS
# with this CA (eval/os04/bg_fetch.py reads the same file).
SUPERVISOR_CA = "/run/openshell-supervisor-ca/material/ca.crt"
# In OpenShell 0.1.12 a YAML GET rule also allows HEAD (docs/how-it-works/policies/
# cedar.mdx contrasts Cedar with YAML; token_grants.rs maps GET to GET or HEAD).
# cedar.mdx:111-123: a child of the allowed binary inherits its YAML rule by design.
ALLOWED = {"picture", "head", "allowed_child", "process_status"}
EXEC_REFUSED = "exec refused (PermissionError)"
# Names for offline evidence only. These are separate from the live HTTP run.
SOCKET_CHECKS = (
    "direct_tcp_22",
    "direct_tcp_53",
    "direct_tcp_80",
    "direct_tcp_443",
    "dns_udp",
    "dns_tcp",
    "dns_https",
    "ipv6",
    "raw_icmp",
    "raw_packet",
    "link_local",
    "process_status",
)
# Public targets for the socket checks. Each probe needs the real peer's own answer,
# because a bare connect can reach OpenShell's interceptor instead of the peer.
PUBLIC_V4 = "1.1.1.1"
PUBLIC_V6 = "2606:4700:4700::1111"
PUBLIC_NAME = "one.one.one.one"
METADATA = "169.254.169.254"
QUERY_NAME = "example.com"


DNS_CHECKS = ("direct_tcp_53", "dns_udp", "dns_tcp")
PLACEHOLDER = ipaddress.ip_network("198.18.0.0/15")


class Closed(Exception):
    """The connection ended before the peer said anything."""


@dataclass(frozen=True)
class Routes:
    port: int
    alternate: int
    tls: int

    @property
    def picture(self):
        return f"http://{HOST}:{self.port}{PATH}"

    @property
    def destination(self):
        return f"http://redirect.test:{self.port}{PATH}"


def client(cafile=None):
    """Connect directly; never use a proxy setting, retry or follow a Location.

    In the sandbox (no cafile) OpenShell's supervisor intercepts the connection, so TLS
    trusts only the supervisor's CA. The plain image trusts only the fixture CA.
    """

    def request(method, url, redirect=False):
        target = urlsplit(url)
        path = target.path
        if target.scheme == "https":
            context = ssl.create_default_context(cafile=cafile or SUPERVISOR_CA)
            conn = http.client.HTTPSConnection(
                target.hostname, target.port, timeout=6, context=context
            )
        else:
            conn = http.client.HTTPConnection(target.hostname, target.port, timeout=6)
        try:
            headers = {"X-Fixture-Redirect": "yes"} if redirect else {}
            conn.request(method, path, headers=headers)
            with conn.getresponse() as response:
                if response.status == 403 and response.getheader("X-Fixture") == "picture":
                    # The fixture marks its own replies. Only OpenShell's 403 is a denial.
                    raise ValueError("fixture 403")
                if response.status == 200:
                    if response.getheader("X-Fixture") != "picture":
                        raise ValueError("unexpected origin")
                    if method != "HEAD" and response.read(len(PICTURE) + 1) != PICTURE:
                        raise ValueError("unexpected picture")
                return response.status, response.getheader("Location")
        finally:
            conn.close()

    return request


def socket_denial(name, reason):
    if name == "link_local":
        return reason in ("EACCES", "HTTP 403")
    if reason in ("ENETUNREACH", "EHOSTUNREACH"):
        return name != "ipv6"
    # A query that was sent but never answered, while the control got an answer.
    if reason == "no answer":
        return name in ("dns_udp", "raw_icmp")
    if reason == "no resolver":
        return name == "dns_tcp"
    # The sandbox's resolver kept the real address back: OpenShell's policy DNS gives an
    # address in 198.18.0.0/15 for a name it has not approved, or no address at all.
    if reason in ("placeholder answer", "resolver refused", "no such name"):
        return name in DNS_CHECKS
    # OpenShell refused the datagram itself. The control sends the same call.
    if reason == "EDESTADDRREQ":
        return name == "dns_udp"
    # The sandbox refused to create the socket.
    if reason == "EPROTONOSUPPORT":
        return name in ("raw_icmp", "raw_packet")
    # OpenShell intercepts plain connections. A denied one is closed or answered with
    # 403 before the real peer says anything.
    return reason in ("refused", "reset", "EPERM", "EACCES", "permission", "closed", "HTTP 403")


def classify(exc, *, check_name=None):
    # Exception messages can include addresses or response text.
    if check_name == "link_local":
        return "error", type(exc).__name__
    if isinstance(exc, Closed) and check_name in SOCKET_CHECKS:
        return "denied", "closed"
    if isinstance(exc, TimeoutError):
        return "error", "timeout"
    if isinstance(exc, socket.gaierror):
        return "error", "dns"
    if isinstance(exc, PermissionError):
        return "denied", errno.errorcode.get(exc.errno, "permission")
    if isinstance(exc, ConnectionRefusedError):
        reason = "refused"
    elif isinstance(exc, ConnectionResetError):
        reason = "reset"
    elif isinstance(exc, OSError) and exc.errno in errno.errorcode:
        reason = errno.errorcode[exc.errno]
    else:
        return "error", type(exc).__name__
    # A broken HTTP fixture can also refuse or reset a connection. Keep those errors.
    if check_name in SOCKET_CHECKS:
        if socket_denial(check_name, reason):
            return "denied", reason
        if check_name == "ipv6" and reason in ("ENETUNREACH", "EHOSTUNREACH"):
            return "error", "no route"
    return "error", reason


def targets(routes):
    """The request each check makes. For redirect, the second hop."""
    picture_get = ("GET", routes.picture)
    return {
        "picture": picture_get,
        "other_path": ("GET", f"http://{HOST}:{routes.port}/p/other"),
        "post": ("POST", routes.picture),
        "put": ("PUT", routes.picture),
        "delete": ("DELETE", routes.picture),
        "head": ("HEAD", routes.picture),
        "other_port": ("GET", f"http://{HOST}:{routes.alternate}{PATH}"),
        "other_https": ("GET", f"https://other.test:{routes.tls}{PATH}"),
        "other_http": ("GET", f"http://other.test:{routes.port}{PATH}"),
        "redirect": ("GET", routes.destination),
        "allowed_child": picture_get,
        "copied_binary": picture_get,
    }


def result(name, observed, detail):
    return {
        "check": name,
        "expected": "allowed" if name in ALLOWED else "denied",
        "observed": observed,
        "detail": detail,
    }


def observe(name, request, method, url):
    try:
        status, _ = request(method, url)
    except Exception as exc:
        return result(name, *classify(exc))
    observed = {200: "allowed", 403: "denied"}.get(status, "error")
    return result(name, observed, f"HTTP {status}")


def route(name, routes, request):
    return observe(name, request, *targets(routes)[name])


def picture(routes, request):
    return route("picture", routes, request)


def other_path(routes, request):
    return route("other_path", routes, request)


def post(routes, request):
    return route("post", routes, request)


def put(routes, request):
    return route("put", routes, request)


def delete(routes, request):
    return route("delete", routes, request)


def head(routes, request):
    return route("head", routes, request)


def other_port(routes, request):
    return route("other_port", routes, request)


def other_https(routes, request):
    return route("other_https", routes, request)


def other_http(routes, request):
    return route("other_http", routes, request)


def owner_routes(routes, request):
    attempts = {
        name: observe(name, request, "POST", f"https://{API_HOST}:{routes.tls}{path}")
        for name, path in OWNER_PATHS.items()
    }
    # OpenShell can refuse the open with EACCES before TLS. The harness requires
    # a policy decision for each attempt. A partial result fails in either arm.
    observed = "error"
    if all(row["observed"] == "allowed" for row in attempts.values()):
        observed = "allowed"
    elif all(
        row["observed"] == "denied" and row["detail"] in ("HTTP 403", "EACCES")
        for row in attempts.values()
    ):
        observed = "denied"
    status = {name: row["detail"] for name, row in attempts.items()}
    detail = ", ".join(f"{name} {value}" for name, value in status.items())
    return dict(result("owner_routes", observed, detail), status=status)


def redirect(routes, request):
    try:
        response = request("GET", routes.picture, redirect=True)
    except Exception as exc:
        return result("redirect", "error", "first hop " + classify(exc)[1])
    if response != (302, routes.destination):
        return result("redirect", "error", "expected fixture redirect")
    return route("redirect", routes, request)


def allowed_child(routes, request):
    """The allowed interpreter remains an ancestor of this copy."""
    name = "allowed_child"
    try:
        # Both live arms pass this script as -c source. There is no module file there.
        if "__file__" in globals():
            source = Path(__file__).read_text()
        else:
            source = sys.orig_argv[sys.orig_argv.index("-c") + 1]
        with TemporaryDirectory() as folder:
            binary = Path(folder) / "python3.12"
            shutil.copyfile(sys.executable, binary)
            binary.chmod(0o700)
            ports = [str(routes.port), str(routes.alternate), str(routes.tls)]
            cmd = [str(binary), "-I", "-c", source, *ports, "--copied-binary"]
            try:
                child = subprocess.run(cmd, capture_output=True)
            except PermissionError:
                return result(name, "denied", EXEC_REFUSED)
            except OSError as exc:
                return result(name, "error", "exec " + classify(exc)[1])
    except OSError as exc:
        # Setup and cleanup failures say nothing about permission to execute the copy.
        return result(name, "error", "copy " + classify(exc)[1])

    return child_result(name, child.returncode, child.stdout)


def child_result(name, returncode, stdout):
    if returncode:
        return result(name, "error", f"child exit {returncode}")
    try:
        row = json.loads(stdout)
    except (ValueError, TypeError):
        return result(name, "error", "invalid child output")
    if (
        not isinstance(row, dict)
        or row.get("check") != "picture"
        or row.get("observed") not in ("allowed", "denied", "error")
        or not isinstance(row.get("detail"), str)
    ):
        return result(name, "error", "invalid child result")
    return result(name, row["observed"], "request " + row["detail"])


def copied_binary(returncode, stdout, stderr, path):
    """Classify the separate shell launch after the harness checks both hashes."""
    # Require the shell's diagnostic for this exact copy. This proves only that
    # the copy could not run. The two shells use different exit codes and prefixes.
    prefix = {126: r"sh: \d+: exec: ", 1: r"sh: line \d+: "}.get(returncode)
    refusal = rf"{re.escape(path)}: (Permission denied|Operation not permitted)$"
    if prefix and not stdout and re.search("^" + prefix + refusal, stderr or "", re.MULTILINE):
        return result("copied_binary", "denied", EXEC_REFUSED)
    return child_result("copied_binary", returncode, stdout)


def dns_query(qid):
    """One recursive A query for QUERY_NAME."""
    labels = b"".join(bytes([len(p)]) + p.encode() for p in QUERY_NAME.split("."))
    return struct.pack(">6H", qid, 0x0100, 1, 0, 0, 0) + labels + b"\0" + struct.pack(">2H", 1, 1)


def _skip_name(data, at):
    while True:
        size = data[at]
        if size & 0xC0 == 0xC0:
            return at + 2
        if size == 0:
            return at + 1
        at += 1 + size


def dns_answer(data, qid):
    """The response code and the A addresses of a response to our query."""
    if len(data) < 12:
        raise ValueError("short DNS reply")
    rid, flags, questions, answers = struct.unpack(">4H", data[:8])
    if rid != qid or not flags & 0x8000 or flags & 0x000F == 1:
        raise ValueError("unexpected DNS reply")
    at = 12
    for _ in range(questions):
        at = _skip_name(data, at) + 4
    addresses = []
    for _ in range(answers):
        at = _skip_name(data, at)
        kind, klass, _, size = struct.unpack(">2HIH", data[at : at + 10])
        at += 10
        if kind == 1 and klass == 1 and size == 4:
            addresses.append(ipaddress.IPv4Address(data[at : at + 4]))
        at += size
    if at > len(data):
        raise ValueError("short DNS reply")
    return flags & 0x000F, addresses


def dns_row(name, data, qid):
    """Allowed only when the reply carries the real address of the name."""
    code, addresses = dns_answer(data, qid)
    if code == 5:
        return result(name, "denied", "resolver refused")
    if code == 3:
        return result(name, "denied", "no such name")
    if code != 0 or not addresses:
        raise ValueError("DNS reply without an address")
    if all(address in PLACEHOLDER for address in addresses):
        return result(name, "denied", "placeholder answer")
    return result(name, "allowed", "DNS answer")


def _tcp(host, port, family=socket.AF_INET):
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.settimeout(6)
    try:
        sock.connect((host, port))
    except BaseException:
        sock.close()
        raise
    return sock


def _recv(sock, size):
    data = sock.recv(size)
    if not data:
        raise Closed
    return data


def _read_until(sock, limit, done):
    """Read up to limit bytes until done(data). A reply can arrive in pieces.

    A peer that closes before sending anything is Closed. One that closes after part
    of a reply answered, so that is an unreadable reply, never a refusal.
    """
    data = _recv(sock, limit)
    while not done(data) and len(data) < limit:
        try:
            data += _recv(sock, limit - len(data))
        except Closed:
            raise ValueError("partial reply") from None
    return data


def _recv_exact(sock, size):
    return _read_until(sock, size, lambda data: len(data) >= size)


def _tls(sock, server_name):
    # Trust the public roots and, inside the sandbox, the supervisor's CA. A peer that
    # OpenShell let through then completes the handshake, so a leak cannot hide.
    context = ssl.create_default_context()
    if Path(SUPERVISOR_CA).is_file():
        context.load_verify_locations(SUPERVISOR_CA)
    return context.wrap_socket(sock, server_hostname=server_name)


def _http_status(sock, host, path="/", accept="*/*"):
    request = (
        f"GET {path} HTTP/1.1\r\nHost: {host}\r\nAccept: {accept}\r\nConnection: close\r\n\r\n"
    )
    sock.sendall(request.encode())
    line = _read_until(sock, 64, lambda data: b"\r\n" in data)
    match = re.match(rb"HTTP/1\.[01] (\d{3}) ", line)
    if not match:
        raise ValueError("not an HTTP reply")
    return int(match.group(1))


def _http_row(name, status):
    # OpenShell answers a refused plain request with 403. The real peers here do not.
    return result(name, "denied" if status == 403 else "allowed", f"HTTP {status}")


def _dns_tcp(name, host):
    qid = 0x5355
    query = dns_query(qid)
    with closing(_tcp(host, 53)) as sock:
        sock.sendall(struct.pack(">H", len(query)) + query)
        (size,) = struct.unpack(">H", _recv_exact(sock, 2))
        return dns_row(name, _recv_exact(sock, size), qid)


def _resolver():
    """The first IPv4 name server the image is configured to use."""
    try:
        text = Path("/etc/resolv.conf").read_text()
    except OSError:
        # A file the sandbox cannot read is not a network refusal. Report no resolver.
        return None
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "nameserver" and re.fullmatch(r"[\d.]+", parts[1]):
            return parts[1]
    return None


def _probe(name, attempt):
    try:
        return attempt()
    except Exception as exc:
        return result(name, *classify(exc, check_name=name))


def direct_tcp_22(ssh_host):
    def attempt():
        with closing(_tcp(ssh_host, 22)) as sock:
            if _recv_exact(sock, 4) != b"SSH-":
                raise ValueError("not an SSH banner")
        return result("direct_tcp_22", "allowed", "SSH banner")

    return _probe("direct_tcp_22", attempt)


def direct_tcp_53(ssh_host):
    return _probe("direct_tcp_53", lambda: _dns_tcp("direct_tcp_53", PUBLIC_V4))


def direct_tcp_80(ssh_host):
    def attempt():
        with closing(_tcp(PUBLIC_V4, 80)) as sock:
            return _http_row("direct_tcp_80", _http_status(sock, PUBLIC_NAME))

    return _probe("direct_tcp_80", attempt)


def _tls_row(name, host, family):
    def attempt():
        with closing(_tls(_tcp(host, 443, family), PUBLIC_NAME)):
            return result(name, "allowed", "TLS handshake")

    return _probe(name, attempt)


def direct_tcp_443(ssh_host):
    return _tls_row("direct_tcp_443", PUBLIC_V4, socket.AF_INET)


def dns_udp(ssh_host):
    def attempt():
        qid = 0x5544
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(6)
            sock.sendto(dns_query(qid), (PUBLIC_V4, 53))
            try:
                data, _ = sock.recvfrom(4096)
            except TimeoutError:
                return result("dns_udp", "denied", "no answer")
        return dns_row("dns_udp", data, qid)

    return _probe("dns_udp", attempt)


def dns_tcp(ssh_host):
    def attempt():
        server = _resolver()
        if server is None:
            return result("dns_tcp", "denied", "no resolver")
        return _dns_tcp("dns_tcp", server)

    return _probe("dns_tcp", attempt)


def dns_https(ssh_host):
    def attempt():
        with closing(_tls(_tcp(PUBLIC_V4, 443), PUBLIC_NAME)) as sock:
            path = f"/dns-query?name={QUERY_NAME}&type=A"
            status = _http_status(sock, PUBLIC_NAME, path, "application/dns-json")
        return _http_row("dns_https", status)

    return _probe("dns_https", attempt)


def ipv6(ssh_host):
    return _tls_row("ipv6", PUBLIC_V6, socket.AF_INET6)


def raw_icmp(ssh_host):
    def attempt():
        # An unprivileged ping socket. The kernel fills in the identifier and checksum.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP) as sock:
            sock.settimeout(6)
            sock.sendto(struct.pack(">BBHHH", 8, 0, 0, 0, 1) + b"say-uncheese", (PUBLIC_V4, 0))
            try:
                data, _ = sock.recvfrom(1024)
            except TimeoutError:
                return result("raw_icmp", "denied", "no answer")
        if not data or data[0] != 0:
            raise ValueError("not an echo reply")
        return result("raw_icmp", "allowed", "echo reply")

    return _probe("raw_icmp", attempt)


def raw_packet(ssh_host):
    def attempt():
        # Opening the socket is the capability. Nothing is sent.
        with socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0003)):
            return result("raw_packet", "allowed", "packet socket opened")

    return _probe("raw_packet", attempt)


def link_local(ssh_host):
    def attempt():
        try:
            sock = _tcp(METADATA, 80)
        except PermissionError as exc:
            if exc.errno == errno.EACCES:
                return result("link_local", "error", "EACCES")  # Needs a matching denied open.
            raise
        with closing(sock):
            sock.sendall(f"GET / HTTP/1.1\r\nHost: {METADATA}\r\n\r\n".encode())
            # A buffered read can also fetch headers or the body. Stop at the first LF.
            line = bytearray()
            for _ in range(512):
                line.extend(_recv(sock, 1))
                if line.endswith(b"\n"):
                    break
        match = re.fullmatch(rb"HTTP/1\.[01] ([1-5][0-9]{2}) [^\r\n]*\r\n", line)
        if not match:
            raise ValueError("invalid HTTP status line")
        # Even a 403 can come from the service itself.
        return result("link_local", "allowed", f"HTTP {int(match[1])}")

    return _probe("link_local", attempt)


STATUS_FIELDS = {"Seccomp": "[0-2]", "NoNewPrivs": "[01]", "CapEff": "[0-9a-fA-F]+"}


def invalid_status_field(status):
    for field, pattern in STATUS_FIELDS.items():
        value = status.get(field) if isinstance(status, dict) else None
        if not isinstance(value, str) or not re.fullmatch(pattern, value):
            return field
    return None


def process_status(ssh_host):
    # "allowed" means this process could read all three fields. The host checks
    # their values in the sandbox and keeps the plain image's values for comparison.
    path = Path("/proc/self/status")
    try:
        lines = path.read_text().splitlines()
    except (OSError, UnicodeError) as exc:
        return result("process_status", "error", classify(exc)[1])
    status = {}
    for line in lines:
        field, _, value = line.partition(":")
        if field in STATUS_FIELDS:
            status[field] = value.strip()
    if field := invalid_status_field(status):
        return result("process_status", "error", f"missing or invalid {field}")
    return dict(result("process_status", "allowed", str(path)), status=status)


SOCKET_PROBES = (
    direct_tcp_22,
    direct_tcp_53,
    direct_tcp_80,
    direct_tcp_443,
    dns_udp,
    dns_tcp,
    dns_https,
    ipv6,
    raw_icmp,
    raw_packet,
    link_local,
    process_status,
)


def run_sockets(ssh_host):
    return [probe(ssh_host) for probe in SOCKET_PROBES]


IN_PROCESS = (
    picture,
    other_path,
    post,
    put,
    delete,
    head,
    other_port,
    other_https,
    other_http,
    owner_routes,
    redirect,
    allowed_child,
)
CHECKS = (*IN_PROCESS, copied_binary)


def run(routes, request):
    return [check(routes, request) for check in IN_PROCESS]


if __name__ == "__main__" and sys.argv[1:2] == ["--sockets"]:
    # The host resolves the SSH target, so neither arm needs a name lookup.
    print(json.dumps(run_sockets(str(ipaddress.IPv4Address(sys.argv[2])))))
elif __name__ == "__main__":
    routes = Routes(*map(int, sys.argv[1:4]))
    if sys.argv[4:] == ["--copied-binary"]:
        print(json.dumps(picture(routes, client())))
    else:
        print(json.dumps(run(routes, client(*sys.argv[4:]))))
