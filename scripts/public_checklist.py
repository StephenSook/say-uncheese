"""Check the files that would be visible in a public checkout."""

import argparse
import hashlib
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
LIMIT = 5_000_000


def problems(root, files):
    errors = []
    licence = root / "LICENSE"
    apache = "c95bae1d1ce0235ecccd3560b772ec1efb97f348a79f0fbe0a634f0c2ccefe2c"
    if licence not in files or hashlib.sha256(licence.read_bytes()).hexdigest() != apache:
        errors.append("wrong licence: expected the repo's Apache-2.0 text")
    if root / "README.md" not in files:
        errors.append("missing README.md")
    for path in sorted(files):
        rel = path.relative_to(root)
        if not path.is_file() or not path.resolve().is_relative_to(root):
            errors.append(f"{rel}: missing file or external link")
            continue
        if path.stat().st_size > LIMIT:
            errors.append(f"{rel}: oversized file")
        if str(rel) != "README.md" and not rel.match("docs/*.md"):
            continue
        # Inline links, images, reference definitions and HTML links.
        text = re.sub(
            r"^(\x60{3}|~~~).*?^\1.*?$|\x60[^\x60]*\x60", "", path.read_text(), flags=re.M | re.S
        )
        for match in re.finditer(
            r"""(?:\]\(\s*|^ {0,3}\[[^\]]+\]:\s*|\b(?:href|src)=["'])"""
            r"""(?:<([^>]+)>|((?:[^\s()"'<>]|\([^()]*\))+))""",
            text,
            re.M,
        ):
            url = urlsplit(match[1] or match[2])
            if url.scheme or url.netloc or not url.path:
                continue
            target = (path.parent / unquote(url.path)).resolve()
            # GitHub shows a folder as a page, so a folder link works if the folder ships a file.
            if target in files and target.is_file():
                continue
            if not (target.is_dir() and any(f.is_relative_to(target) for f in files)):
                errors.append(f"{rel}: broken link to {url.path}")
    return errors


def main():
    listing = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT
    )
    files = {ROOT / os.fsdecode(name) for name in listing.split(b"\0") if name}
    if errors := problems(ROOT, files):
        raise SystemExit("\n".join(errors))
    subprocess.run(["bash", "scripts/check_forbidden_files.sh"], cwd=ROOT, check=True)
    env = os.environ.copy()
    with tempfile.TemporaryDirectory() as tmp:
        if env.get("CI") == "true" and "SAY_UNCHEESE_DENY" not in env:
            # Forks cannot access the private list. Check public key-file markers instead.
            deny = Path(tmp) / "deny"
            kinds = ("", "RSA ", "EC ", "DSA ", "OPENSSH ", "ENCRYPTED ")
            deny.write_text("".join(f"-----BEGIN {kind}PRIVATE KEY-----\n" for kind in kinds))
            env["SAY_UNCHEESE_DENY"] = str(deny)
            print("CI uses public private-key markers. Run locally for the private deny list.")
        subprocess.run(
            [sys.executable, "-I", "scripts/check_private_leak.py"], cwd=ROOT, env=env, check=True
        )
    print(f"public checklist passed for {len(files)} files")


def selftest():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        (root / "docs").mkdir()
        doc = root / "docs/test.md"
        licence = root / "LICENSE"
        licence.write_bytes((ROOT / "LICENSE").read_bytes())
        readme = root / "README.md"
        readme.write_text("[test](docs/test.md#ok) [folder](docs)")
        doc.write_text("[ok](../README.md)")
        asset = root / "art.bin"
        asset.touch()
        files = {doc, licence, readme, asset}
        assert not problems(root, files)
        # A folder that ships no file is not a page on GitHub.
        (root / "empty").mkdir()
        doc.write_text("[bad](../empty)")
        if not any("broken link to ../empty" in message for message in problems(root, files)):
            raise SystemExit("missed a link to an empty folder")
        print("rejected empty folder")
        doc.write_text("[bad](missing.md)")
        with asset.open("wb") as f:
            f.truncate(LIMIT + 1)
        licence.write_text("MIT")
        errors = problems(root, files)
        for error in ("broken link", "oversized", "wrong licence"):
            if not any(error in message for message in errors):
                raise SystemExit(f"missed {error}")
            print(f"rejected {error}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--selftest", action="store_true")
    if parser.parse_args().selftest:
        selftest()
    else:
        main()
