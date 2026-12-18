"""Offline release CLIs and HTTP replies backed by files under a test directory."""

import json
import os
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CASE = (ROOT / "case").read_text()
PROJECT = "prj_LZeSVOsFyBkXAoYKfwcSqKptEQNy"
ORG = "team_2qTzvz9OIGdUuoCkvzgY0sQR"


def record(*args):
    with (ROOT / "calls").open("a") as log:
        print(" ".join(args), file=log)


def fetch(base, path, mirror, **kwargs):
    host = "netlify" if mirror else "vercel"
    record("GET", host, path)
    return (ROOT / (host + "-files") / (path[1:] or "index.html")).read_bytes()


def npm(args):
    (ROOT / args[0]).write_text(json.dumps(sorted(os.environ)))
    record("private", str(os.umask(0o077) == 0o077))
    record("untracked", str(Path("untracked").exists()))
    if args == ["run", "build"]:
        dist = Path("dist")
        dist.mkdir()
        stamp = {"sha": os.environ["SAY_UNCHEESE_BUILD_SHA"], "build": "release"}
        (dist / "front.json").write_text(json.dumps(stamp))
        (dist / "index.html").write_text('<meta name="say-uncheese-build" content="release">')
        (dist / "app.js").write_text("app")


def page(data):
    now = datetime.now(UTC)
    row = {"state": "ready", "context": "production", "created_at": now.isoformat()}
    if CASE not in {"cap", "page-error", "prior-month"}:
        return []
    if data.get("page", 1) == 1:
        rows = [row] * 11 + [dict(row, context="preview")] * 89
        if CASE == "prior-month":
            rows[-1] = dict(
                row,
                created_at=now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).strftime(
                    "%Y-%m-%dT00:00:00+01:00"
                ),
            )
        return rows
    if CASE == "page-error":
        print("private response")
        sys.exit(2)
    return [row]


def cli(tool, args):
    record(tool, *args)
    if tool == "npm":
        return npm(args)
    if args == ["--version"]:
        version = "Vercel CLI 68.9.0" if tool == "vercel" else "netlify-cli/27.30.2"
        if CASE == tool + "-beta":
            version += "-beta.1"
        print(version + (" linux-x64 node-v24" if tool == "netlify" else ""))
        sys.exit(int(CASE == tool + "-exit"))
    if args[0] == "link":
        linked = {"projectId": PROJECT, "orgId": "other" if CASE == "org" else ORG}
        Path(".vercel/project.json").write_text(json.dumps(linked))
    elif args[:2] == ["project", "inspect"]:
        project = "other" if CASE == "project" else PROJECT
        if "--json" not in args:
            print("ID", PROJECT)
        else:
            print(json.dumps({"id": project, "name": args[2], "owner": {"slug": args[4]}}))
    elif args[0] == "ls":
        print("https://latest.vercel.app")
    elif args[0] == "api":
        data = json.loads(args[args.index("--data") + 1])
        if args[1] == "getSite":
            print(
                json.dumps(
                    {"name": "say-uncheese", "id": "site", "published_deploy": {"id": "n-old"}}
                )
            )
        elif args[1] == "listSiteDeploys":
            record("page", str(data.get("page")), str(data.get("per_page")))
            print(json.dumps(page(data)))
        else:
            sys.exit(3)
    elif args[0] == "deploy":
        if CASE == "noisy" and tool == "netlify":
            for i in range(40):
                print("diagnostic", i, file=sys.stderr)
            sys.exit(2)
        src = ".vercel/output/static" if tool == "vercel" else "web/dist"
        shutil.copytree(src, ROOT / (tool + "-files"))
        print("https://new.vercel.app" if tool == "vercel" else '{"deploy_id":"n-new"}')
    else:
        sys.exit(3)


if __name__ == "__main__":
    cli(Path(sys.argv[0]).name, sys.argv[1:])
