"""Pin the API contract: schema/openapi.json must hash to the value in schema/VERSION.json.

A change to the schema needs a new version line (api-vN+1 with the new hash), and the git tag
of that name must never point at a different schema. Exit 0 when both hold, 1 otherwise.

usage: python3 -I scripts/check_api_version.py [--repo PATH] [--no-git]
"""

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

TAG = re.compile(r"api-v[1-9][0-9]*")


def problems(repo: Path, *, use_git: bool = True) -> list[str]:
    found = []
    try:
        pin = json.loads((repo / "schema" / "VERSION.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return [f"schema/VERSION.json is unreadable ({error}); write {{tag, sha256}}."]
    tag, digest = pin.get("tag"), pin.get("sha256")
    if not isinstance(tag, str) or not TAG.fullmatch(tag):
        found.append("schema/VERSION.json tag must look like api-v1, api-v2 and so on.")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        found.append("schema/VERSION.json sha256 must be 64 lowercase hex characters.")
        return found
    actual = hashlib.sha256((repo / "schema" / "openapi.json").read_bytes()).hexdigest()
    if actual != digest:
        found.append(
            f"schema/openapi.json changed (sha256 {actual}). Write a new version in "
            "schema/VERSION.json with this hash and the next api-vN tag, then tag the merge."
        )
    if use_git and not found:
        shown = subprocess.run(
            ["git", "-C", str(repo), "show", f"refs/tags/{tag}:schema/openapi.json"],
            capture_output=True,
        )
        if shown.returncode == 0 and hashlib.sha256(shown.stdout).hexdigest() != digest:
            found.append(f"Tag {tag} already names a different schema. Use the next api-vN tag.")
    return found


def main(argv: list[str]) -> int:
    repo = Path(argv[argv.index("--repo") + 1]) if "--repo" in argv else Path.cwd()
    found = problems(repo, use_git="--no-git" not in argv)
    for line in found:
        print(line, file=sys.stderr)
    if not found:
        print("api version: OK")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
