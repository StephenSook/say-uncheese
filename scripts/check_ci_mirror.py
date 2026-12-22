"""Compare CI commands in order, including the working directory of each step."""

import re
from pathlib import Path

import yaml

# A step name alone must not let a new gate bypass the mirror.
INSTALL = "The local environment already has the pinned tools."
CADDY = "The Linux runner downloads Caddy and starts a recording server."
EXCEPTIONS = {
    "pin=\"$(grep '^zizmor==' requirements-dev.txt)\"": INSTALL,
    'python -m pip install --disable-pip-version-check "$pin"': INSTALL,
    "python -m pip install --disable-pip-version-check -r requirements-dev.txt": INSTALL,
    "for manifest in $(git ls-files '*Cargo.toml'); "
    'do cargo fetch --locked --manifest-path "$manifest"; done': INSTALL,
    'python3 -I scripts/check_python_shards.py "${{ needs.python.result }}" 4': (
        "Local pytest runs the full suite. Only Actions produces matrix results and artifacts."
    ),
    "rustup toolchain install 1.100.1 --profile minimal --component rustfmt,clippy": INSTALL,
    "rustup override set 1.100.1": INSTALL,
    'bash scripts/install_gitleaks.sh "$RUNNER_TEMP"': INSTALL,
    "python -m venv .venv": INSTALL,
    ".venv/bin/python -m pip install --disable-pip-version-check -r requirements-dev.txt": INSTALL,
    "npm ci": INSTALL,
    "npx playwright install --with-deps chromium": INSTALL,
    "python3 -I deploy/tests/caddy_behaviour.py": CADDY,
    'python3 -I deploy/tests/caddy_behaviour.py --install-to "$RUNNER_TEMP/caddy-bin"': CADDY,
    'echo "$RUNNER_TEMP/caddy-bin" >> "$GITHUB_PATH"': CADDY,
}


def pipeline(line):
    # Keep logical OR and quoted patterns separate from shell pipelines.
    for inner in re.findall(r"\$\(([^()]*)\)", line):
        if pipeline(inner):
            return True
    bare = re.sub(r"""'(?:[^']*)'|"(?:\\.|[^"\\])*"|\\.""", "word", line)
    code, _, comment = bare.partition("#")
    if not re.search(r"(?<!\|)\|(?!\|)", code):
        return False
    display = re.fullmatch(
        r"(?:echo|printf) [^;&|<>$]+ *\| *(?:cat|head|tail)(?: [\w -]+)? *", code
    )
    return not (display and re.fullmatch(r"\s*pipe-ok:\s*\S.*", comment))


def commands(text):
    for line in text.replace("\\\n", " ").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if pipeline(line):
            raise SystemExit(f"unsafe pipeline: {line}")
        yield line


def local_commands(makefile):
    active = False
    for raw in makefile.splitlines():
        if raw.startswith("\t"):
            for line in commands(raw.replace("$$", "$").lstrip().removeprefix("@")):
                if active:
                    yield line
        elif raw.strip() and not raw.startswith("#"):
            if pipeline(raw):
                raise SystemExit(f"unsafe pipeline: {raw}")
            active = raw.strip() == "ci-local:"


def ci_commands(workflow):
    for name, job in workflow["jobs"].items():
        defaults = job.get("defaults", {}).get("run", {})
        for step in job["steps"]:
            if "run" not in step:
                continue
            directory = step.get("working-directory", defaults.get("working-directory"))
            for line in commands(step["run"]):
                if line in EXCEPTIONS:
                    continue
                if name == "pr-body" and step.get("name") == "Check the pull request body":
                    # Only a pull_request event supplies the body.
                    continue
                yield f"cd {directory} && {line}" if directory else line


def main():
    workflow = yaml.safe_load(Path(".github/workflows/ci.yml").read_text())
    required = list(ci_commands(workflow))
    if not required or not Path("Makefile").is_file():
        raise SystemExit("missing CI gates or Makefile")
    local = list(local_commands(Path("Makefile").read_text()))
    cursor = 0
    for line in required:
        try:
            cursor = local.index(line, cursor) + 1
        except ValueError:
            raise SystemExit(f"missing or out of order in ci-local: {line}") from None
    print(f"CI mirror: {len(required)} commands matched in order")


if __name__ == "__main__":
    main()
