"""Run the remote Bash payload in a temporary directory, with VM commands stubbed."""

import fcntl
import json
import os
import shlex
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

vm = Path(os.environ["FAKE_VM"])
args = sys.argv[1:]
with (vm / "calls").open("a") as log:
    print(json.dumps(args), file=log)

if args[:2] == ["compute", "scp"]:
    archive = Path(args[-2])
    with tarfile.open(archive) as tar:
        (vm / "members").write_text(json.dumps(tar.getnames()))
    upload = vm / archive.name
    shutil.copyfile(archive, upload)
    if os.environ.get("FAIL_TRANSFER") == "scp":
        sys.exit(42)
    if os.environ.get("CORRUPT"):
        upload.write_bytes(b"bad upload")
    sys.exit(0)

assert args[:2] == ["compute", "ssh"]
command = shlex.split(args[args.index("--command") + 1])
if command[:2] == ["rm", "-f"]:
    [path] = command[2:]
    assert path.startswith("/tmp/su-src-") and path.endswith(".tar")
    (vm / Path(path).name).unlink(missing_ok=True)
    sys.exit(0)
if os.environ.get("FAIL_TRANSFER") == "ssh":
    sys.exit(42)
assert command[:2] == ["sudo", "-E"]
assert command[2:7] == ["flock", "-n", "-E", "75", "/run/say-uncheese.lock"]
lock = (vm / "lock").open("a")
try:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    sys.exit(int(command[5]))
assert command[7:10] == ["bash", "-s", "--"]
if contender := os.environ.pop("CONTENDER", None):
    # Hold the lock until the competing invocation finishes its cleanup.
    loser = subprocess.run(["bash", contender, command[11]], stdin=subprocess.DEVNULL)
    assert loser.returncode == 75
script = sys.stdin.read().replace("/opt/say-uncheese", str(vm / "prefix"))
script = script.replace("/tmp/su-src-", str(vm / "su-src-"))
script = script.replace("/etc/systemd/system/", "./etc/systemd/system/")
stubs = r"""
set -eu
ln() { echo "ln $*" >> events; command ln "$@"; }
mv() {
    echo "mv $*" >> events
    [ "$1" = -T ] || exit 2
    if [ "$3" = "$prefix/${FAIL_SWAP:-none}" ]; then return 1; fi
    python3 -B -c 'import os,sys; os.replace(*sys.argv[1:])' "$2" "$3"
}
chown() { echo "chown $*" >> events; }
sha256sum() { shasum -a 256 "$@"; }
systemctl() {
    echo "systemctl $*" >> events
    if [ "$1" = daemon-reload ]; then
        [ ! -e etc/systemd/system/say-uncheese-api.service.d/owner.conf ] || return 1
        [ ! -e fail-reload ] || return 1
    fi
    if [ "$1" = restart ] && [ "$2" = say-uncheese-picture.service ]; then
        cat prefix/app/legacy > served
    fi
}
test() {
    [ "$1" = -S ] || exit 2
    echo "socket $2" >> events
    [[ "${DOWN:-}" != socket || "$(<prefix/app/RELEASE)" != "${FAULT_SHA:-}" ]]
}
sleep() { :; }
curl() {
    echo "probe ${!#}" >> events
    if [[ "${!#}" == *:8080/status.json ]]; then echo '{"workshops_open":0}'; return; fi
    if [ -n "${FAULT_SHA:-}" ] && [ "$(<prefix/app/RELEASE)" != "$FAULT_SHA" ]; then
        cat served
        return
    fi
    case "${!#}" in
        *:"${DOWN:-none}"/*) return 7 ;;
        *:"${STALE:-none}"/*) echo unknown ;;
        *) cat served ;;
    esac
}
"""
result = subprocess.run(command[7:], input=stubs + script, text=True, cwd=vm)
sys.exit(result.returncode)
