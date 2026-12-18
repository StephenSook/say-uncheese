#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
python3 -B -I - <<'PY'
import re
import subprocess
from pathlib import Path


def unquoted(line):
    # Ignore comments, quoted words and backslash escapes.
    tokens = re.finditer(r"""'(?:[^']*)'|"(?:\\.|[^"\\])*"|\\.|(?:^|\s)#.*|[a-zA-Z]+://""", line)
    return any(re.fullmatch(r"[a-zA-Z]+://", token[0]) for token in tokens)


assert unquoted("fetch " + "https:" + "//example.invalid")
assert not unquoted('fetch "https://example.invalid"')
assert unquoted('echo "ok" ' + "http:" + "//example.invalid")
files = subprocess.check_output(
    ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"]
).decode().split("\0")
checked = 0
errors = []
for name in files:
    if name.startswith(".codex-steps/"):
        continue
    if not (name.endswith(".sh") or name.startswith("scripts/hooks/")):
        continue
    checked += 1
    lines = Path(name).read_text().splitlines()
    if not lines or lines[0] != "#!/usr/bin/env bash":
        errors.append(f"{name}: wrong shebang")
    for number, line in enumerate(lines, 1):
        if unquoted(line):
            errors.append(f"{name}:{number}: unquoted URL")
if errors:
    raise SystemExit("\n".join(errors))
if not checked:
    raise SystemExit("no scripts found")
print(f"checked {checked} shell scripts and hooks")
PY
