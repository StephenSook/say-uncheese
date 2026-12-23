"""Build the helper tool table from the workshop's OpenClaw captures."""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INPUTS = ROOT / "evidence/tools"
OUTPUT = ROOT / "docs/WHERE-TOOLS-RUN.md"
PROFILE = ROOT / "openclaw/profile/config.json5.tmpl"

# services/workshop/live.py uses the helper name as the profile and session suffix.
# The broker reads the session key from list only. Keep the explain command in sync.
HELPER = "helper-1"
SESSION = f"agent:main:{HELPER}"
CLI = f"openclaw --profile {HELPER} sandbox"
CAPTURE = f"""Use the running workshop's gateway environment from the repo root.
mkdir -p evidence/tools && {CLI} explain --session {SESSION} --json > evidence/tools/explain.json
{CLI} list --json > evidence/tools/list.json"""


def check_registry(listing):
    """Match HelperProfile.sandboxes, including repeated records for one runtime."""
    containers = listing["containers"]
    if not isinstance(containers, list):
        raise ValueError("expected a list of containers")
    names = set()
    for box in containers:
        if box.get("backendId") != "openshell":
            continue
        if box["sessionKey"].split(":workspace:", 1)[0] != SESSION:
            continue
        name = box["containerName"]
        if not isinstance(name, str) or not name.strip():
            raise ValueError("missing OpenShell container name")
        names.add(name)
    if len(names) != 1:
        raise ValueError(f"expected one OpenShell sandbox for {SESSION}, found {len(names)}")


def render(explain, listing):
    """Use the same explain fields as tests/live/test_sandbox_explain.py."""
    sandbox = explain["sandbox"]
    backend, scope = sandbox["backend"], sandbox["scope"]
    if (sandbox["mode"], backend, scope) != ("all", "openshell", "session"):
        raise ValueError("expected OpenShell for every session with session scope")
    if sandbox["sessionIsSandboxed"] is not True or explain["elevated"]["enabled"] is not False:
        raise ValueError("expected a sandboxed session with elevated execution off")
    check_registry(listing)

    # The sandbox can add view_image alongside read. The global deny still applies.
    profile = json.loads(PROFILE.read_bytes())["tools"]
    tools = profile["sandbox"]["tools"]["allow"]
    allowed = sandbox["tools"]["allow"]
    if not isinstance(allowed, list) or not tools or "view_image" not in profile["deny"]:
        raise ValueError("invalid helper tool policy")
    if set(allowed) - {"view_image"} != set(tools) or set(tools).intersection(profile["deny"]):
        raise ValueError("sandbox tools differ from the helper profile")

    lines = [
        "# Where each helper tool runs",
        "",
        f"OpenClaw assigns `{SESSION}` to one OpenShell sandbox. It disables elevated execution.",
        "",
        "| Helper tool | Runs in | Backend | Scope | Policy |",
        "| --- | --- | --- | --- | --- |",
    ]
    for tool in tools:
        lines.append(
            f"| `{tool}` | OpenShell sandbox | `{backend}` | `{scope}` | "
            "`tools.sandbox.tools.allow` |"
        )
    lines += [
        "",
        "The [helper profile](../openclaw/profile/config.json5.tmpl) denies `view_image`.",
        "The [base policy](../policy/helper.base.yaml) limits file and network access.",
        "",
        "The [session settings](../evidence/tools/explain.json) and",
        "[sandbox list](../evidence/tools/list.json) show the configuration.",
        "They do not trace individual calls.",
    ]
    return ("\n".join(lines) + "\n").encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--inputs", type=Path, default=INPUTS)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    try:
        if args.inputs.resolve() != INPUTS and args.output.resolve() == OUTPUT:
            raise ValueError("use a separate --output for test inputs")
        explain = json.loads((args.inputs / "explain.json").read_bytes())
        listing = json.loads((args.inputs / "list.json").read_bytes())
        page = render(explain, listing)
        if args.check:
            if not args.output.is_file() or args.output.read_bytes() != page:
                raise ValueError(f"stale or missing file {args.output.name}")
        else:
            args.output.write_bytes(page)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
        print(f"CANNOT VERIFY tool table. {error}", file=sys.stderr)
        if isinstance(error, FileNotFoundError):
            print(CAPTURE, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
