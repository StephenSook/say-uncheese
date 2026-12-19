#!/usr/bin/env bash
# Compare the source with the two inventories without sourcing any example values.
set -euo pipefail
cd "$(dirname "$0")/.."
python3 -B -I - <<'PY'
import ast
import re
import subprocess
from pathlib import Path

names = set()


def python_reads(path, text):
    tree = ast.parse(text, filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and node.args:
            func = ast.unparse(node.func)
            if func in {"os.getenv", "os.environ.get", "os.environ.pop", "os.environ.setdefault",
                        "_root", "_env"}:
                arg = node.args[0]
            else:
                continue
        elif isinstance(node, ast.Subscript) and ast.unparse(node.value) == "os.environ":
            if not isinstance(node.ctx, ast.Load):
                continue
            arg = node.slice
        else:
            continue
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            names.add(arg.value)
        elif isinstance(arg, ast.Name):
            for match in re.finditer(
                rf"""\b{arg.id}\s*(?::\s*str\s*)?=\s*["']([A-Z_]\w*)["']""", text
            ):
                names.add(match[1])

    # Follow the origin classes, configurable auth fields and test fixture selectors.
    names.update(re.findall(r"""(?:token_env|auth_env)\s*=\s*["']([A-Z_]\w*)["']""", text))
    if path.name == "test_inflight_cut.py":
        for kind in ("PICTURE", "BACKGROUND"):
            for template in re.findall(r'f"([A-Z_]*\{upper\}[A-Z_]*)"', text):
                names.add(template.format(upper=kind))
        names.update(re.findall(r'_asset\("\w+", "(\w+)"', text))
    if path.name == "ask_access.py" and "os.environ.get(name" in text:
        names.update({"HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy"})
    if "Sessions.from_env(name)" in text:
        names.update(re.findall(r'name = "(\w+)"', text))


def shell_reads(text):
    local = {"BASH_SOURCE"}
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        names.update(set(re.findall(r"\$\{?([A-Z_][A-Z_0-9]*)", line)) - local)
        if match := re.match(r"\s*([A-Z_]\w*)=", line):
            local.add(match[1])


files = subprocess.check_output(
    ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"]
).decode().split("\0")
for name in files:
    if not name or name.startswith(".codex-steps/") or name in {
        "scripts/env.example.sh", "scripts/check_env.sh"
    }:
        continue
    path = Path(name)
    if path.suffix == ".py":
        python_reads(path, path.read_text())
    elif name.startswith((".github/workflows/", "scripts/hooks/")) or (
        name.startswith(("deploy/", "scripts/")) and path.suffix in {".sh", ".service"}
    ):
        text = path.read_text()
        shell_reads(text)
        names.update(re.findall(r"\$\{\{\s*env\.([a-zA-Z_]\w*)", text))
    elif path.suffix in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte",
                         ".kt", ".kts", ".java", ".swift", ".rs"}:
        text = re.sub(r"(?m)^\s*//.*$", "", path.read_text())
        names.update(re.findall(
            r"""(?:process\.env|import\.meta\.env|ProcessInfo\.processInfo\.environment)"""
            r"""\s*(?:\.|\[\s*["'])([a-zA-Z_]\w*)""", text
        ))
        names.update(re.findall(
            r"""(?:System\.getenv|env::var(?:_os)?|getenv)\(\s*["']([a-zA-Z_]\w*)""", text
        ))

docs = {}
for line in Path("docs/ENV.md").read_text().splitlines():
    if re.match(r"^\|\s*`?[A-Za-z_]\w*`?\s*\|", line) and not line.startswith("| Name |"):
        key, owner, secret, default = (part.strip() for part in line.strip("|").split("|"))
        if not owner or secret not in {"yes", "no"} or not default:
            raise SystemExit("incomplete environment row")
        docs[key.strip("`")] = secret

errors = []
examples = set()
for line in Path("scripts/env.example.sh").read_text().splitlines():
    if not line.strip() or line.lstrip().startswith("#"):
        continue
    match = re.fullmatch(r"export ([a-zA-Z_]\w*)=(.*)", line)
    if not match:
        raise SystemExit("expected one export per line")
    key, value = match.groups()
    examples.add(key)
    value = value.strip().strip("\"'")
    if (docs.get(key) == "yes" and value or re.search(r"sk-|ghp_|AKIA|AIza|github_pat_", value)
            or re.fullmatch(r"[a-zA-Z0-9+/=_-]{21,}", value)
            or re.search(r"[a-zA-Z0-9+]{21,}", value)):
        errors.append(f"unsafe example: {key}")
for reason, missing in (
    ("undocumented", names - docs.keys()), ("unused", docs.keys() - names),
    ("example mismatch", examples ^ docs.keys())
):
    errors.extend(f"{reason}: {key}" for key in sorted(missing))
if errors:
    raise SystemExit("\n".join(errors))
if not names:
    raise SystemExit("no environment reads found")
print(f"environment: {len(names)} names checked")
PY
