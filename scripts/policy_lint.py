"""Lint OpenShell policy files: every rule enforced, Landlock required, no templates.

Usage: python3 -I scripts/policy_lint.py [DIR]   (default: policy/)

Fails (exit 1) on:
- an endpoint without `enforcement: enforce` (OpenShell's default is `audit`, which
  logs a request and then allows it)
- an endpoint that is not `protocol: rest` with at least one rule, or a rule that is not GET
- Landlock compatibility other than `hard_requirement` (for example `best_effort`)
- a process that runs as root, or no run_as_user / run_as_group
- any template: a `template`, `workload_template`, `extends`, `include` or `path_template`
  key, or a `{{ }}` / `${ }` placeholder in any value
- a wildcard host anywhere, a wildcard path outside `boundary/`, or a non-literal binary
- the one exception, the card intake (`host.openshell.internal:8091`): it may POST and use a
  wildcard path, but only with exactly INTAKE_RULES and only for the card worker binary
- fewer than 3 policy files walked (an empty walk is not a pass)
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import yaml

TEMPLATE_KEYS = {"template", "workload_template", "extends", "include", "path_template"}
PLACEHOLDER = re.compile(r"\{\{|\$\{")
WILDCARD = re.compile(r"[*?\[\]]")
MIN_FILES = 3
# The card worker GETs its job plan and POSTs its card to the host intake. Nothing else on
# that endpoint, and no other program, may use it.
INTAKE = ("host.openshell.internal", 8091)
INTAKE_RULES = {("GET", "/intake/*/plan"), ("POST", "/intake/*")}
INTAKE_BINARIES = ["/usr/local/libexec/say-uncheese/card-worker"]


def intake_pairs(rules) -> set | None:
    """The intake's (method, path) pairs, or None for any shape other than exact allows."""
    if not isinstance(rules, list):
        return None
    pairs = set()
    for r in rules:
        if not isinstance(r, dict) or set(r) != {"allow"}:
            return None
        allow = r["allow"]
        if not isinstance(allow, dict) or set(allow) != {"method", "path"}:
            return None
        if not all(isinstance(allow[k], str) for k in ("method", "path")):
            return None
        pair = (allow["method"], allow["path"])
        if pair in pairs:
            return None
        pairs.add(pair)
    return pairs


def intake_binaries(binaries) -> list | None:
    """The intake's binary paths, or None for any shape other than `- path: <text>`."""
    if not isinstance(binaries, list):
        return None
    paths = []
    for b in binaries:
        if not isinstance(b, dict) or set(b) != {"path"} or not isinstance(b["path"], str):
            return None
        paths.append(b["path"])
    return paths


def walk(node, path=""):
    """Yield (dotted_path, key, value) for every mapping entry and list item."""
    if isinstance(node, dict):
        for k, v in node.items():
            here = f"{path}.{k}" if path else str(k)
            yield here, k, v
            yield from walk(v, here)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            here = f"{path}[{i}]"
            yield here, None, v
            yield from walk(v, here)


def lint(path: Path, root: Path) -> list[str]:
    errors: list[str] = []
    rel = path.relative_to(root)
    is_boundary = rel.parts[0] == "boundary"
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except UnicodeDecodeError:
        return [f"{rel}: not UTF-8 text"]
    except yaml.YAMLError as exc:
        return [f"{rel}: not valid YAML ({exc.__class__.__name__})"]
    if not isinstance(doc, dict):
        return [f"{rel}: top level must be a mapping"]

    for where, key, value in walk(doc):
        if key in TEMPLATE_KEYS:
            errors.append(f"{rel}: {where}: template reference; write the policy out in full")
        if isinstance(value, str) and PLACEHOLDER.search(value):
            errors.append(f"{rel}: {where}: placeholder in a value; write the literal value")

    if doc.get("version") != 1:
        errors.append(f"{rel}: version must be 1")

    compat = (doc.get("landlock") or {}).get("compatibility")
    if compat != "hard_requirement":
        errors.append(f"{rel}: landlock.compatibility is {compat!r}; set hard_requirement")

    proc = doc.get("process") or {}
    for field in ("run_as_user", "run_as_group"):
        val = str(proc.get(field, "")).strip()
        if val in ("", "0", "root"):
            errors.append(f"{rel}: process.{field} is {val or 'missing'}; run as a non-root id")

    for name, rule in (doc.get("network_policies") or {}).items():
        where = f"network_policies.{name}"
        endpoints = (rule or {}).get("endpoints") or []
        if not endpoints:
            errors.append(f"{rel}: {where}: no endpoints")
        for i, ep in enumerate(endpoints):
            at = f"{where}.endpoints[{i}]"
            if ep.get("enforcement") != "enforce":
                found = ep.get("enforcement", "missing (OpenShell default: audit)")
                errors.append(f"{rel}: {at}: enforcement is {found}; set enforce")
            if ep.get("protocol") != "rest":
                errors.append(f"{rel}: {at}: protocol must be rest (an L4 rule allows any path)")
            host = str(ep.get("host", ""))
            if not host or WILDCARD.search(host):
                errors.append(f"{rel}: {at}: host {host!r} must be one literal name")
            rules = ep.get("rules") or []
            if not rules:
                errors.append(f"{rel}: {at}: no rules; list each allowed method and path")
            if (host, ep.get("port")) == INTAKE and not ep.get("ports"):
                if intake_pairs(rules) != INTAKE_RULES:
                    errors.append(
                        f"{rel}: {at}: intake rules must be exactly {sorted(INTAKE_RULES)}"
                    )
                if intake_binaries((rule or {}).get("binaries")) != INTAKE_BINARIES:
                    errors.append(
                        f"{rel}: {where}: intake binaries must be exactly {INTAKE_BINARIES}"
                    )
                continue
            for j, r in enumerate(rules):
                if intake_pairs([r]) is None:
                    msg = "each rule must be `- allow:` with exactly method and path as text"
                    errors.append(f"{rel}: {at}.rules[{j}]: {msg}")
                    continue
                allow = r["allow"]
                if allow.get("method") != "GET":
                    errors.append(f"{rel}: {at}.rules[{j}]: method must be GET")
                p = str(allow.get("path", ""))
                if not p.startswith("/"):
                    errors.append(f"{rel}: {at}.rules[{j}]: path must start with /")
                if WILDCARD.search(p) and not is_boundary:
                    msg = "wildcard path only allowed in boundary/"
                    errors.append(f"{rel}: {at}.rules[{j}]: {msg}")
        binaries = (rule or {}).get("binaries") or []
        if not binaries:
            errors.append(f"{rel}: {where}: no binaries; name the one program allowed")
        for b in binaries:
            if intake_binaries([b]) is None:
                errors.append(f"{rel}: {where}: each binary must be `- path: <absolute path>`")
                continue
            bp = b["path"]
            if not bp.startswith("/") or WILDCARD.search(bp):
                errors.append(f"{rel}: {where}: binary {bp!r} must be one absolute path")
    return errors


def lint_or_report(path: Path, root: Path) -> list[str]:
    """Any shape the checks did not expect is a problem with a message, never a crash."""
    try:
        return lint(path, root)
    except (AttributeError, TypeError, KeyError, RecursionError) as exc:
        return [f"{path.relative_to(root)}: unexpected policy shape ({exc.__class__.__name__})"]


def main(argv: list[str]) -> int:
    root = Path(argv[1] if len(argv) > 1 else "policy")
    files = sorted(p for p in root.rglob("*") if p.suffix in (".yaml", ".yml"))
    errors = [e for f in files for e in lint_or_report(f, root)]
    for e in errors:
        print(f"policy_lint: {e}")
    if len(files) < MIN_FILES:
        print(f"policy_lint: walked {len(files)} files under {root}, want at least {MIN_FILES}")
        return 1
    if errors:
        print(f"policy_lint: FAIL, {len(errors)} problem(s) in {len(files)} files")
        return 1
    print(f"policy_lint: OK, {len(files)} files walked")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
