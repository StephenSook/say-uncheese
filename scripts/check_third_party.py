"""Regenerate third-party credits from the checkout and local metadata."""

import argparse
import json
import os
import re
import subprocess
import tomllib
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "THIRD-PARTY.md"
NOTICE = "Keep the licence and notices."
# Start with a digit. Each separator must introduce a nonempty segment.
VERSION = r"[0-9](?:[A-Za-z0-9]|[.+!-][A-Za-z0-9])*"
PIN = re.compile(rf"([\w.-]+)(?:\[[^\]]*\])?\s*==\s*({VERSION})(?:\s*;.*)?")


def python_licence(name, version):
    try:
        data = metadata.metadata(name)
    except metadata.PackageNotFoundError:
        return "UNKNOWN"
    if data["Version"] != version:
        return "UNKNOWN"
    for field in ("License-Expression", "License"):
        value = data.get(field, "").strip()
        if value and "\n" not in value:
            return value
    for label in data.get_all("Classifier", []):
        if label.startswith("License :: OSI Approved :: "):
            return label.split(" :: ")[-1]
    return "UNKNOWN"


def crates(lock):
    manifest = lock.with_name("Cargo.toml")
    licences = {}
    try:
        result = subprocess.run(
            [
                "cargo",
                "metadata",
                "--offline",
                "--locked",
                "--format-version",
                "1",
                "--manifest-path",
                str(manifest),
            ],
            capture_output=True,
        )
    except FileNotFoundError:
        result = None
    if result and result.returncode == 0:
        for pkg in json.loads(result.stdout)["packages"]:
            licences[pkg["name"], pkg["version"]] = pkg.get("license")
    cache = Path(os.getenv("CARGO_HOME", Path.home() / ".cargo")) / "registry/src"
    for pkg in tomllib.loads(lock.read_text())["package"]:
        name, version = pkg["name"], pkg["version"]
        source = "cargo metadata --offline"
        licence = licences.get((name, version))
        if not licence:
            if "source" in pkg:
                source = "Cargo registry cache"
                candidates = sorted(cache.glob(f"*/{name}-{version}/Cargo.toml"))
            else:
                source = str(manifest)
                candidates = [manifest] if manifest.is_file() else []
            for path in candidates:
                package = tomllib.loads(path.read_text()).get("package", {})
                if (package.get("name"), package.get("version")) == (name, version):
                    licence = package.get("license")
                    break
        yield name, version, f"{lock} ({source})", licence or "UNKNOWN", NOTICE


def npm_packages(lock):
    def dependencies(items):
        for name, pkg in items.items():
            yield name, pkg
            yield from dependencies(pkg.get("dependencies", {}))

    data = json.loads(lock.read_text())
    if "packages" not in data:
        yield from dependencies(data["dependencies"])
        return
    for path, pkg in data["packages"].items():
        if path and not pkg.get("link"):
            yield pkg.get("name") or path.split("node_modules/")[-1], pkg


def mobile_packages(path):
    if path.name == "Package.resolved":
        data = json.loads(path.read_text())
        for pin in data.get("object", data)["pins"]:
            state = pin["state"]
            yield pin.get("identity") or pin["package"], state.get("version") or state["revision"]
    else:
        catalog = tomllib.loads(path.read_text())
        for item in catalog.get("libraries", {}).values():
            if isinstance(item, str):
                yield item.rsplit(":", 1)
                continue
            name = item.get("module") or f"{item['group']}:{item['name']}"
            version = item.get("version", "managed")
            if isinstance(version, dict) and "ref" in version:
                version = catalog["versions"][version["ref"]]
            yield name, str(version)


def inventory():
    config = tomllib.loads((ROOT / "scripts/services.toml").read_text())
    supplied = config.get("licences", {})
    for item in config["service"]:
        yield item["name"], "service", item["source"], item["licence"] or "UNKNOWN", item["credit"]
    listing = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"]
    )
    paths = {Path(os.fsdecode(p)) for p in listing.split(b"\0") if p}
    if Path("scripts/services.toml") not in paths:
        raise SystemExit("Missing service inventory")
    for path in sorted(paths):
        if path.parts[0] == ".codex-steps":
            continue
        if path.match("requirements*.txt"):
            # Hashed locks continue one pin over several lines and add --hash options.
            for line in path.read_text().replace("\\\n", " ").splitlines():
                pin = line.partition("#")[0].strip()
                if not pin or (pin.startswith(("-r ", "-c ")) and "--hash=" not in pin):
                    continue
                pin = re.sub(r"\s--hash=sha256:[0-9a-f]{64}(?=\s|$)", "", " " + pin).strip()
                match = PIN.fullmatch(pin)
                if not match:
                    raise SystemExit(f"Expected pinned dependencies in {path}")
                name, version = match.groups()
                yield name, version, f"PyPI ({path})", python_licence(name, version), NOTICE
        elif path.name == "Cargo.lock":
            yield from crates(path)
        elif path.name == "package-lock.json":
            for name, pkg in npm_packages(path):
                yield name, pkg["version"], f"npm ({path})", pkg.get("license") or "UNKNOWN", NOTICE
        elif path.match("*.versions.toml") or path.name == "Package.resolved":
            for name, version in mobile_packages(path):
                licence = supplied.get(f"{name}@{version}", "UNKNOWN")
                yield name, version, str(path), licence, NOTICE
        font = path.suffix.lower() in {".ttf", ".otf", ".woff2"}
        if font or path.parts[0] == "art":
            licence = supplied.get(str(path), "UNKNOWN")
            if (
                font
                and licence != "UNKNOWN"
                and not (Path(licence).is_file() and Path(licence).stat().st_size)
            ):
                raise SystemExit(f"missing licence file for {path}: {licence}")
            for sibling in sorted(paths):
                if (
                    sibling.parent == path.parent
                    and sibling.stem.upper()
                    in {"OFL", "LICENSE", "LICENCE", "COPYING", path.stem.upper() + ".LICENSE"}
                    and sibling.stat().st_size
                ):
                    licence = str(sibling)
                    break
            yield path.name, "asset", str(path), licence, NOTICE


def main():
    os.chdir(ROOT)
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = parser.parse_args()
    rows = sorted(set(inventory()))
    lines = [
        "# Third-party credits",
        "",
        "Run `python -B scripts/check_third_party.py --write` after a dependency change.",
        "Service entries describe intended use.",
        "",
        "| Name | Version | Source | Licence | How we credit it |",
        "| --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(str(c).replace("|", "&#124;") for c in row) + " |")
    output = "\n".join(lines) + "\n"
    missing = [row[0] for row in rows if row[3] == "UNKNOWN"]
    if args.write:
        # Write the rows so they can be read, but never call a report with gaps a success.
        REPORT.write_text(output)
        if missing:
            raise SystemExit("Wrote THIRD-PARTY.md with UNKNOWN licence: " + ", ".join(missing))
    elif not REPORT.is_file() or REPORT.read_text() != output:
        raise SystemExit("THIRD-PARTY.md is stale. Run --write.")
    elif missing:
        raise SystemExit("UNKNOWN licence: " + ", ".join(missing))
    print(f"third-party credits: {len(rows)} rows")


if __name__ == "__main__":
    main()
