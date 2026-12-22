"""OC08 gates for the ClawHub package. Standard library only.

scripts/plugin_package_check.sh runs the real tools (the pinned ClawHub CLI and
SkillSpector) and hands their JSON to the commands here:

  pin           package.json declares the OpenClaw version the worker pins
  validate F    the Plugin Inspector passed with no breakage, warning or issue
  dryrun F      the publish preview names this package, this commit, real files
  skills F...   every SkillSpector report is complete and SAFE, nothing is HIGH
                or CRITICAL, and every finding left is triaged with a reason;
                --write or --check keeps reports/skillspector.txt in step
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PLUGIN = REPO / "openclaw/plugin"
PROVISION = REPO / "deploy/provision.sh"
TRIAGE = REPO / "reports/skillspector-triage.json"
REPORT = REPO / "reports/skillspector.txt"
NAME = "say-uncheese"
FAMILY = "code-plugin"
BLOCKING = {"HIGH", "CRITICAL"}
VERSION = re.compile(r"[0-9]{4}\.[0-9]+\.[0-9]+")


class Failed(Exception):
    pass


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise Failed(reason)


def load(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError) as exc:
        raise Failed(f"{path}: not readable JSON ({type(exc).__name__})") from None
    require(isinstance(data, dict), f"{path}: expected a JSON object")
    return data


def pinned_openclaw(provision: Path = PROVISION) -> str:
    found = re.findall(r'(?m)^OPENCLAW_VERSION="([^"]*)"$', provision.read_text())
    require(len(found) == 1, f"{provision}: expected one OPENCLAW_VERSION line")
    require(VERSION.fullmatch(found[0]) is not None, f"{provision}: bad OpenClaw version")
    return found[0]


def check_pin(package: dict, version: str) -> None:
    openclaw = package.get("openclaw")
    require(isinstance(openclaw, dict), "package.json: no openclaw block")
    compat = openclaw.get("compat") or {}
    build = openclaw.get("build") or {}
    require(package.get("name") == NAME, f"package.json: name is not {NAME}")
    require(
        compat.get("pluginApi") == f">={version}",
        f"package.json: openclaw.compat.pluginApi must be >={version}",
    )
    require(
        compat.get("minGatewayVersion") == version,
        f"package.json: openclaw.compat.minGatewayVersion must be {version}",
    )
    require(
        build.get("openclawVersion") == version,
        f"package.json: openclaw.build.openclawVersion must be {version}",
    )


def check_validate(report: dict, version: str) -> None:
    target = report.get("targetOpenClaw") or {}
    summary = report.get("summary") or {}
    require(target.get("version") == version, f"inspected OpenClaw is not {version}")
    require(target.get("status") == "ok", "the target OpenClaw did not load")
    require(report.get("status") == "pass", f"Plugin Inspector status {report.get('status')}")
    for key in ("breakageCount", "warningCount", "deprecationWarningCount", "issueCount"):
        require(summary.get(key) == 0, f"Plugin Inspector {key} is {summary.get(key)}")
    require(report.get("issues") == [], "Plugin Inspector listed issues")
    fixtures = report.get("fixtures") or []
    require(
        [f.get("id") for f in fixtures] == [NAME], "Plugin Inspector did not inspect this plugin"
    )
    require(fixtures[0].get("status") == "ok", "the plugin fixture did not load")


def check_dryrun(preview: dict, commit: str) -> None:
    require(re.fullmatch(r"[0-9a-f]{40}", commit) is not None, "commit is not 40 hex")
    require(preview.get("name") == NAME, f"preview name is not {NAME}")
    require(preview.get("family") == FAMILY, f"preview family is not {FAMILY}")
    require(preview.get("commit") == commit, "preview commit is not this commit")
    require(
        preview.get("source") == f"github:StephenSook/say-uncheese@{commit}:openclaw/plugin",
        "preview source is not this repo, commit and folder",
    )
    package = load(PLUGIN / "package.json")
    require(preview.get("version") == package.get("version"), "preview version differs")
    require(isinstance(preview.get("files"), int) and preview["files"] > 0, "preview has no files")
    require(isinstance(preview.get("totalBytes"), int) and preview["totalBytes"] > 0, "empty")


def finding_key(target: str, issue: dict) -> str:
    where = issue.get("location") or {}
    return f"{target}:{issue.get('id')}:{where.get('file')}:{where.get('start_line')}"


def check_skills(reports: dict[str, dict], triage: dict) -> list[str]:
    """Return the report lines. Raise Failed on any gate."""
    reasons = triage.get("findings")
    require(isinstance(reasons, dict), "triage: no findings map")
    seen = set()
    lines = []
    for target in sorted(reports):
        report = reports[target]
        risk = report.get("risk_assessment") or {}
        done = report.get("analysis_completeness") or {}
        require(report.get("execution_successful") is True, f"{target}: scan did not finish")
        require(done.get("is_complete") is True, f"{target}: scan is incomplete")
        require(done.get("coverage_percent") == 100.0, f"{target}: coverage below 100")
        require(risk.get("recommendation") == "SAFE", f"{target}: not SAFE")
        require(report.get("suppressed_count") == 0, f"{target}: findings were suppressed")
        lines.append(
            f"{target}: {risk['recommendation']}, score {risk.get('score')}/100, "
            f"{len(report.get('issues') or [])} finding(s)"
        )
        for issue in report.get("issues") or []:
            key = finding_key(target, issue)
            severity = issue.get("severity")
            require(severity not in BLOCKING, f"{key}: {severity}")
            reason = reasons.get(key)
            require(isinstance(reason, str) and reason.strip(), f"{key}: not triaged")
            seen.add(key)
            lines.append(f"  {severity} {key}: {reason}")
    stale = sorted(set(reasons) - seen)
    require(not stale, f"triage lists findings the scan no longer reports: {stale}")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pin")
    v = sub.add_parser("validate")
    v.add_argument("report", type=Path)
    d = sub.add_parser("dryrun")
    d.add_argument("preview", type=Path)
    d.add_argument("--commit", required=True)
    s = sub.add_parser("skills")
    s.add_argument("reports", nargs="+", help="NAME=PATH, one per scanned target")
    s.add_argument("--header", required=True, help="tool versions, written into the report")
    mode = s.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    try:
        version = pinned_openclaw()
        if args.cmd == "pin":
            check_pin(load(PLUGIN / "package.json"), version)
        elif args.cmd == "validate":
            check_validate(load(args.report), version)
        elif args.cmd == "dryrun":
            check_dryrun(load(args.preview), args.commit)
        else:
            reports = {}
            for item in args.reports:
                name, sep, path = item.partition("=")
                require(bool(sep) and bool(name), f"{item}: use NAME=PATH")
                require(name not in reports, f"{name}: scanned twice")
                reports[name] = load(Path(path))
            text = args.header + "\n" + "\n".join(check_skills(reports, load(TRIAGE))) + "\n"
            if args.write:
                REPORT.write_text(text)
            else:
                require(REPORT.read_text() == text, f"{REPORT} is stale: rerun with --write")
    except Failed as exc:
        print(f"plugin package check: FAIL: {exc}", file=sys.stderr)
        return 1
    print(f"plugin package check: {args.cmd} OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
