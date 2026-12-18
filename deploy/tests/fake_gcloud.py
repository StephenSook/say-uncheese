"""Run the remote Bash payload in a temporary directory, with VM commands stubbed."""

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
    if os.environ.get("CORRUPT"):
        upload.write_bytes(b"bad upload")
    sys.exit(0)

assert args[:2] == ["compute", "ssh"]
command = shlex.split(args[args.index("--command") + 1])
assert command[:2] == ["sudo", "-E"]
assert command[2:4] == ["flock", "-n"]
assert command[5:8] == ["bash", "-s", "--"]
script = sys.stdin.read().replace("/opt/say-uncheese", str(vm / "prefix"))
script = script.replace("/tmp/su-src-", str(vm / "su-src-"))
stubs = r"""
set -eu
ln() { echo "ln $*" >> events; command ln "$@"; }
mv() {
    echo "mv $*" >> events
    [ "$1" = -T ] || exit 2
    python3 -B -c 'import os,sys; os.replace(*sys.argv[1:])' "$2" "$3"
}
chown() { echo "chown $*" >> events; }
sha256sum() { shasum -a 256 "$@"; }
systemctl() { echo "systemctl $*" >> events; }
sleep() { :; }
curl() {
    echo "probe ${!#}" >> events
    case "${!#}" in
        *:"${DOWN:-none}"/*) return 7 ;;
        *:"${STALE:-none}"/*) echo unknown ;;
        *) cat prefix/app/RELEASE ;;
    esac
}
"""
result = subprocess.run(["bash", "-s", "--", *command[8:]], input=stubs + script, text=True, cwd=vm)
sys.exit(result.returncode)
