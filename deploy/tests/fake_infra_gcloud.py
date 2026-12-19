"""Run the IAP shell payload against a temporary worker and fake interpreter."""

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

vm = Path(os.environ["FAKE_VM"])
args = sys.argv[1:]
if Path(sys.argv[0]).name == "sudo":
    if args[0] == "systemd-run":
        with (vm / "units").open("a") as log:
            print(json.dumps(args), file=log)
        for arg in args[: args.index("--")]:
            if arg.startswith("--setenv=OPENSHELL_PREFIX="):
                os.environ["OPENSHELL_PREFIX"] = arg.split("=", 2)[2]
            if arg.startswith("--property=WorkingDirectory="):
                os.chdir(arg.split("=", 2)[2])
        args = args[args.index("--") + 1 :]
        assert args[0] in {str(vm / "prefix/venv/bin/python"), str(vm / ".venv/bin/python")}
    else:
        assert args[:2] == ["-u", "uncheese-gw"]
        args = args[2:]
        with (vm / "as-gateway").open("a") as log:
            print(*args, file=log)
    if args[0] == "tar" and "-cf" in args:
        # More padding than any pipe holds, so a reader that stops at the end marker fails here.
        code = subprocess.run(args).returncode
        sys.stdout.buffer.write(bytes(1 << 20))
        sys.stdout.flush()
        sys.exit(code)
    os.execvp(args[0], args)

with (vm / "calls").open("a") as log:
    print(json.dumps(args), file=log)

if args[:2] == ["compute", "scp"]:
    assert "--recurse" in args
    remote, target = args[-2:]
    assert remote.startswith("test-worker:/tmp/su-infra-")
    source = vm / Path(remote).name
    assert source.is_dir()
    fault = os.environ.get("FAIL_TRANSFER")
    if fault == "missing":
        sys.exit(0)
    if fault == "empty":
        Path(target).mkdir()
    else:
        shutil.copytree(source, target)
    sys.exit(42 if fault == "scp" else 0)

assert args[:2] == ["compute", "ssh"]
assert args[args.index("--command") - 1] == "test-worker"
command = shlex.split(args[args.index("--command") + 1])
if command[:2] == ["rm", "-rf"]:
    assert command[-1].startswith("/tmp/su-infra-")
    shutil.rmtree(vm / Path(command[-1]).name)
    sys.exit(0)

assert command[:3] == ["bash", "-s", "--"]
assert command[3].startswith("/tmp/su-infra-")
command[3] = str(vm / Path(command[3]).name)
script = sys.stdin.read().replace("/opt/say-uncheese", str(vm / "prefix"))
stubs = """
mkdir() {
    if [[ "${FAKE_STDIN_READER:-}" == mkdir ]]; then cat >> "$FAKE_VM/stdin"; fi
    command mkdir "$@"
}
sudo() {
    if [[ "${FAKE_STDIN_READER:-}" == sudo ]]; then cat >> "$FAKE_VM/stdin"; fi
    "$FAKE_VM/sudo" "$@"
}
"""
# Leave a line for the EXIT trap to swallow if it inherits the script input.
script += "\n# end of remote input\n"
result = subprocess.run(command, cwd=vm, input=stubs + script, text=True)
sys.exit(result.returncode)
