"""Run the browser renderer script with a fake host and a fake Rust toolchain."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path("scripts/card_wasm.sh")
BUILT = "crates/card-core/target/wasm32-unknown-unknown/release/card_core.wasm"
PUBLIC = "web/public/card-core.wasm"


def tree(tmp_path, system, machine):
    (tmp_path / "scripts").mkdir()
    shutil.copy(SCRIPT, tmp_path / SCRIPT)
    (tmp_path / "crates/card-core").mkdir(parents=True)
    (tmp_path / "web/public").mkdir(parents=True)
    (tmp_path / PUBLIC).write_bytes(b"\0asm-public")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "uname").write_text(
        f'#!/bin/sh\ncase "$1" in -s) echo {system} ;; -m) echo {machine} ;; *) exit 9 ;; esac\n'
    )
    # The fake toolchain records that a build ran and leaves the public bytes as output.
    (bin_dir / "rustup").write_text(
        "#!/bin/sh\n"
        f'touch "{tmp_path}/built-ran"\n'
        f'mkdir -p "{(tmp_path / BUILT).parent}"\n'
        f'cp "{tmp_path / PUBLIC}" "{tmp_path / BUILT}"\n'
    )
    for name in ("uname", "rustup"):
        (bin_dir / name).chmod(0o755)
    return bin_dir


def run(tmp_path, bin_dir):
    env = dict(os.environ, PATH=f"{bin_dir}:/usr/bin:/bin")
    return subprocess.run(
        ["bash", str(tmp_path / SCRIPT), "--check"],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.parametrize(("system", "machine"), [("Darwin", "arm64"), ("Linux", "aarch64")])
def test_other_hosts_are_refused_before_any_build(tmp_path, system, machine):
    result = run(tmp_path, tree(tmp_path, system, machine))
    assert result.returncode == 3, result.stderr
    assert "Linux x86_64" in result.stderr
    assert not (tmp_path / "built-ran").exists()
    assert (tmp_path / PUBLIC).read_bytes() == b"\0asm-public"


def test_linux_x86_64_builds_and_compares(tmp_path):
    result = run(tmp_path, tree(tmp_path, "Linux", "x86_64"))
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "built-ran").exists()
    assert "matches Rust 1.100.1" in result.stdout
