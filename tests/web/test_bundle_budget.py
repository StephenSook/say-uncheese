import runpy
import subprocess
import sys
from pathlib import Path

SCRIPT = Path("scripts/bundle_budget.py").resolve()
LIMIT = runpy.run_path(str(SCRIPT))["LIMIT"]


def budget(folder, *args):
    return subprocess.run(
        [sys.executable, "-I", SCRIPT, "--dist", folder, *args], text=True, capture_output=True
    )


def test_initial_files_only(tmp_path):
    files = {
        "index.html": '<script type="module" src="/main.js"></script>'
        '<link rel="stylesheet" href="style.css"><img src="logo.png">'
        '<link rel="modulepreload" href="shared.js">',
        "main.js": 'import "./shared.js";import("lazy.js");const face=`/font.woff2`;',
        "shared.js": 'export {x} from "./nested.js";',
        "nested.js": "export const x=1;",
        "style.css": 'body {background: url("./paper.svg?v=1"),url("data:image/svg+xml,'
        "%3Crect filter='url(%23paper)'%3E\")}",
        "logo.png": "logo",
        "paper.svg": "paper",
        "font.woff2": "font",
    }
    for name, data in files.items():
        (tmp_path / name).write_text(data)
    (tmp_path / "lazy.js").write_bytes(b"x" * 3_000_001)
    result = budget(tmp_path, "--check")
    assert result.returncode == 0, result.stderr
    assert "lazy.js" not in result.stdout
    assert all(result.stdout.count(name) == 1 for name in files)
    assert f"Total: {sum(map(len, files.values()))} bytes" in result.stdout
    (tmp_path / "paper.svg").unlink()
    assert budget(tmp_path, "--check").returncode == 1


def test_budget_boundary(tmp_path):
    html = '<img src="/hero.webp">'
    (tmp_path / "index.html").write_text(html)
    hero = tmp_path / "hero.webp"
    hero.write_bytes(b"x" * (LIMIT - len(html)))
    assert budget(tmp_path, "--check").returncode == 0
    with hero.open("ab") as stream:
        stream.write(b"x")
    assert budget(tmp_path).returncode == 0
    over = budget(tmp_path, "--check")
    assert over.returncode == 1
    assert f"Total: {LIMIT + 1} bytes" in over.stdout
