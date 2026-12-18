"""The sealed card worker depends on OpenShell's syscall filter (measured 2026-12-18).

`card-worker` is dumpable between its connects and its exec into `card-sealed`. A same-uid
process that could call `pidfd_getfd` or `process_vm_readv` in that window could copy the
admitted picture socket or read memory. OpenShell's seccomp filter refuses those calls inside
the sandbox. This test goes red if a new OpenShell stops refusing them, and its control proves
the probe finds the hole when no filter is present. Run:
    SAY_UNCHEESE_LIVE=1 pytest tests/live/test_sandbox_syscalls.py -m live
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from services.broker.gateway import Gateway

pytestmark = pytest.mark.live

REPO = Path(__file__).resolve().parents[2]
IMAGE = "say-uncheese-sandbox:dev"
PROBE = Path(__file__).with_name("probes") / "sandbox_syscalls.py"
CANARY = "PHOTO-BYTES-CANARY"


@pytest.fixture(scope="module")
def image() -> str:
    subprocess.run(
        ["docker", "build", "-q", "-t", IMAGE, str(REPO / "sandbox")],
        check=True, capture_output=True, text=True, timeout=900,
    )  # fmt: skip
    return IMAGE


def test_helper_cannot_take_sockets_or_read_memory(image, tmp_path):
    with Gateway(name="su-syscalls", evidence=tmp_path / "gateway") as gw:
        gw.create_sandbox("syscalls", image, REPO / "policy/helper.base.yaml")
        out = gw.exec("syscalls", "/usr/bin/python3.12", "-I", "-c", PROBE.read_text(), timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    found = json.loads(out.stdout)
    assert found["uid"] == 1000
    # A bad fd gets EBADF from the kernel; any other answer came from the filter.
    for call, result in found["direct"].items():
        if call.startswith("open "):
            assert result != "opened", call
        else:
            assert result["ret"] == -1 and result["errno"] != "Bad file descriptor", (call, result)
    for name in ("dumpable_child", "sealed_child"):
        child = found[name]
        assert child["pidfd_open"]["ret"] == -1, (name, child)
        assert "pidfd_getfd" not in child and "stolen_socket_reads" not in child, (name, child)
        assert child["process_vm_readv"]["ret"] == -1, (name, child)
        assert CANARY not in json.dumps(child)


def test_probe_finds_the_hole_without_the_filter(image):
    out = subprocess.run(
        ["docker", "run", "--rm", "--user", "1000:1000", "--network", "none",
         "--security-opt", "seccomp=unconfined", "-v", f"{PROBE}:/probe/syscalls.py:ro",
         image, "/usr/bin/python3.12", "-I", "/probe/syscalls.py"],
        capture_output=True, text=True, timeout=120, check=False,
    )  # fmt: skip
    assert out.returncode == 0, out.stderr[-2000:]
    found = json.loads(out.stdout)
    dumpable = found["dumpable_child"]
    assert dumpable["stolen_socket_reads"] == "ping"
    assert dumpable["process_vm_readv"]["data"] == CANARY
    sealed = found["sealed_child"]
    assert sealed["pidfd_getfd"]["ret"] == -1 and sealed["process_vm_readv"]["ret"] == -1
