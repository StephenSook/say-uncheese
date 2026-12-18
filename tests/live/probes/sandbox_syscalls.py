"""Run as the helper uid inside the sandbox. Can a same-uid process take a socket out of,
or read the memory of, a dumpable child? Control: the same against a sealed child."""

import ctypes
import json
import os
import platform
import socket
import time

libc = ctypes.CDLL(None, use_errno=True)
arch = platform.machine()
NR = {
    "aarch64": {
        "pidfd_open": 434,
        "pidfd_getfd": 438,
        "process_vm_readv": 270,
        "process_vm_writev": 271,
        "pidfd_send_signal": 424,
    },
    "x86_64": {
        "pidfd_open": 434,
        "pidfd_getfd": 438,
        "process_vm_readv": 310,
        "process_vm_writev": 311,
        "pidfd_send_signal": 424,
    },
}[arch]


def sys_call(name, *args):
    ctypes.set_errno(0)
    r = libc.syscall(NR[name], *[ctypes.c_long(a) for a in args])
    return r, ctypes.get_errno()


class IOV(ctypes.Structure):
    _fields_ = [("base", ctypes.c_void_p), ("len", ctypes.c_size_t)]


def child(seal):
    a, b = socket.socketpair()
    secret = ctypes.create_string_buffer(b"PHOTO-BYTES-CANARY")
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(r)
        if seal:
            libc.prctl(4, 0, 0, 0, 0)  # PR_SET_DUMPABLE 0
        os.write(w, json.dumps({"fd": a.fileno(), "addr": ctypes.addressof(secret)}).encode())
        os.close(w)
        time.sleep(30)
        os._exit(0)
    os.close(w)
    info = json.loads(os.read(r, 4096))
    os.close(r)
    out = {"child_pid": pid, "sealed": seal}
    pidfd, e = sys_call("pidfd_open", pid, 0)
    out["pidfd_open"] = {"ret": pidfd, "errno": os.strerror(e) if pidfd < 0 else 0}
    if pidfd >= 0:
        fd, e = sys_call("pidfd_getfd", pidfd, info["fd"], 0)
        out["pidfd_getfd"] = {"ret": fd, "errno": os.strerror(e) if fd < 0 else 0}
        if fd >= 0:
            got = socket.socket(fileno=fd)
            b.sendall(b"ping")
            out["stolen_socket_reads"] = got.recv(4).decode()
    buf = ctypes.create_string_buffer(18)
    local, remote = IOV(ctypes.addressof(buf), 18), IOV(info["addr"], 18)
    n, e = sys_call(
        "process_vm_readv", pid, ctypes.addressof(local), 1, ctypes.addressof(remote), 1, 0
    )
    out["process_vm_readv"] = {
        "ret": n,
        "errno": os.strerror(e) if n < 0 else 0,
        "data": buf.raw.decode(errors="replace") if n > 0 else "",
    }
    os.kill(pid, 9)
    os.waitpid(pid, 0)
    return out


def classify(name, *args):
    """Bad arguments: the kernel answers EBADF/EINVAL/ESRCH; a seccomp filter answers first."""
    r, e = sys_call(name, *args)
    return {"ret": r, "errno": os.strerror(e) if r < 0 else 0}


direct = {
    "pidfd_getfd(-1, 0, 0)": classify("pidfd_getfd", -1, 0, 0),
    "pidfd_send_signal(-1, 0, 0, 0)": classify("pidfd_send_signal", -1, 0, 0, 0),
    "process_vm_writev(1, 0, 0, 0, 0, 0)": classify("process_vm_writev", 1, 0, 0, 0, 0, 0),
    "process_vm_readv(1, 0, 0, 0, 0, 0)": classify("process_vm_readv", 1, 0, 0, 0, 0, 0),
}
try:
    open("/proc/1/mem", "r+b").close()
    direct["open /proc/1/mem r+b"] = "opened"
except OSError as exc:
    direct["open /proc/1/mem r+b"] = exc.strerror


status = {
    k: v.strip()
    for k, v in (line.split(":", 1) for line in open("/proc/self/status") if ":" in line)
}
print(
    json.dumps(
        {
            "arch": arch,
            "uid": os.getuid(),
            "kernel": platform.release(),
            "Seccomp": status.get("Seccomp"),
            "Seccomp_filters": status.get("Seccomp_filters"),
            "direct": direct,
            "dumpable_child": child(False),
            "sealed_child": child(True),
        },
        indent=1,
    )
)
