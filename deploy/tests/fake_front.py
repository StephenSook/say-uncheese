"""Offline release CLIs and HTTP replies backed by files under a test directory."""

import json
import os
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CASE = (ROOT / "case").read_text()
SITE_ID = "4c20d7bb-3f7f-4e68-8e2a-36602533590e"
PROJECT = "prj_LZeSVOsFyBkXAoYKfwcSqKptEQNy"
ORG = "team_2qTzvz9OIGdUuoCkvzgY0sQR"


def record(*args):
    with (ROOT / "calls").open("a") as log:
        print(" ".join(args), file=log)


def fetch(base, path, mirror, **kwargs):
    host = "netlify" if mirror else "vercel"
    record("GET", host, path)
    if CASE == "repair" and not mirror:
        return (Path("web/dist") / (path[1:] or "index.html")).read_bytes()
    if (
        mirror
        and path == "/app.js"
        and CASE
        in {"check", "moved-vercel", "moved-netlify", "rollback-noop", "restore-error", "repair"}
    ):
        if CASE.startswith("moved-"):
            (ROOT / (CASE.removeprefix("moved-") + ".current")).write_text("other")
        return b"changed"
    return (ROOT / (host + "-files") / (path[1:] or "index.html")).read_bytes()


def npm(args):
    home = Path.home()
    info = {
        "names": sorted(os.environ),
        "home": str(home),
        "mode": home.stat().st_mode & 0o777,
        "work": str(Path.cwd().parents[1]),
        "cache": dict(os.environ).get("npm_config_cache"),
    }
    (ROOT / args[0]).write_text(json.dumps(info))
    if args == ["--version"] and CASE == "npm-home":
        print("private detail", file=sys.stderr)
        sys.exit(2)
    record("private", str(os.umask(0o077) == 0o077))
    record("untracked", str(Path("untracked").exists()))
    if args[0] == "ci":
        Path("node_modules").mkdir()
    if args == ["run", "build"]:
        dist = Path("dist")
        dist.mkdir()
        stamp = {"sha": os.environ["SAY_UNCHEESE_BUILD_SHA"], "build": "release"}
        (dist / "front.json").write_text(json.dumps(stamp))
        (dist / "index.html").write_text('<meta name="say-uncheese-build" content="release">')
        (dist / "app.js").write_text("app")
        if CASE == "linked-output":
            (dist / "source").symlink_to("../example")


def page(data):
    now = datetime.now(UTC)
    row = {"state": "ready", "context": "production", "created_at": now.isoformat()}
    if CASE not in {"cap", "page-error", "prior-month"}:
        return []
    cap = int((ROOT / "cap").read_text())
    assert 1 < cap < 100
    if data.get("page", 1) == 1:
        # A full page holds one deploy fewer than the cap; the second page reaches it.
        rows = [row] * (cap - 1) + [dict(row, context="preview")] * (101 - cap)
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
        if CASE == "failed-build" and args == ["run", "build"]:
            print("private detail", file=sys.stderr)
            sys.exit(2)
        return npm(args)
    with (ROOT / "hosts").open("a") as log:
        print(json.dumps([tool, os.environ.get("HOME")]), file=log)
    targets = ("VERCEL_ORG_ID", "VERCEL_PROJECT_ID") if tool == "vercel" else ("NETLIFY_SITE_ID",)
    for name in targets:
        if name in os.environ:
            record("inherited", name)
    if args == ["--version"]:
        version = "Vercel CLI 68.9.0" if tool == "vercel" else "netlify-cli/27.30.2"
        if CASE == tool + "-beta":
            version += "-beta.1"
        print(version + (" linux-x64 node-v24" if tool == "netlify" else ""))
        sys.exit(int(CASE == tool + "-exit"))
    pointer = ROOT / (tool + ".current")
    current = pointer.read_text() if pointer.exists() else tool[0] + "-old"
    if args[0] == "link":
        linked = {"projectId": PROJECT, "orgId": "other" if CASE == "org" else ORG}
        Path(".vercel/project.json").write_text(json.dumps(linked))
    elif args[:2] == ["project", "inspect"]:
        if CASE == "missing-project":
            print("private detail", file=sys.stderr)
            sys.exit(2)
        project = "other" if CASE == "project" else PROJECT
        if "--json" not in args:
            print("ID", PROJECT)
        else:
            print(json.dumps({"id": project, "name": args[2], "owner": {"slug": args[4]}}))
    elif args[0] == "ls":
        print("https://latest.vercel.app")
    elif args[0] == "inspect":
        assert "--json" in args
        if CASE == "unsafe-id":
            print(json.dumps({"id": "https://private.invalid/", "url": "old.vercel.app"}))
            return
        if CASE == "alias-error":
            sys.exit(2)
        # Only the production alias can be missing; a deployment URL always resolves.
        if CASE == "no-vercel" and not pointer.exists() and args[1] != "https://new.vercel.app":
            # What vercel 68.9.0 prints for an alias that was never deployed (seen 2026-12-18).
            print(
                f'Error: Can\'t find the deployment "{args[1].removeprefix("https://")}" '
                'under the context "ssookra-7703s-projects"',
                file=sys.stderr,
            )
            sys.exit(1)
        elif CASE == "bad-id":
            print('{"id":"","uid":7,"url":"old.vercel.app"}')
        elif args[1] == "https://new.vercel.app":
            print('{"id":"v-new","url":"new.vercel.app"}')
        else:
            print(json.dumps({"id": "", "uid": current, "url": current + ".vercel.app"}))
    elif args[0] == "rollback":
        # Real Vercel turns off auto-assignment of production domains after a rollback
        # (vercel.com/docs/instant-rollback, read 2026-12-19); only a promote turns it back on.
        pointer.write_text(args[1])
        (ROOT / "vercel.pinned").write_text("rollback")
    elif args[0] == "promote":
        if CASE == "promote-error":
            print("private detail", file=sys.stderr)
            sys.exit(1)
        target = "v-new" if args[1] == "https://new.vercel.app" else args[1]
        pointer.write_text(target)
        (ROOT / "vercel.pinned").unlink(missing_ok=True)
        (ROOT / "vercel.promoted").write_text(target)
    elif args[0] == "api":
        data = json.loads(args[args.index("--data") + 1])
        if args[1] == "getSite":
            if CASE == "site-list":
                print("[]")
                return
            if CASE == "site-error" or (CASE == "lost-site" and pointer.exists()):
                sys.exit(2)
            published = None if CASE == "no-netlify" and not pointer.exists() else {"id": current}
            site_id = "other" if CASE == "wrong-site" else SITE_ID
            site = {"name": "say-uncheese", "id": site_id, "published_deploy": published}
            print(json.dumps(site))
        elif args[1] == "restoreSiteDeploy":
            record("restore", data["site_id"], data["deploy_id"])
            if CASE != "rollback-noop":
                pointer.write_text(data["deploy_id"])
            if CASE == "restore-error":
                sys.exit(1)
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
        src = ".vercel/output/static"
        if tool == "netlify":
            src = args[args.index("--dir") + 1]
            stage = {
                "cwd": str(Path.cwd()),
                "mode": Path.cwd().stat().st_mode & 0o777,
                "paths": sorted(str(p) for p in Path().rglob("*")),
                "config": Path("netlify.toml").read_text(),
            }
            (ROOT / "stage").write_text(json.dumps(stage))
        else:
            linked = json.loads(Path(".vercel/project.json").read_bytes())
            record("linked", linked["orgId"], linked["projectId"])
        shutil.copytree(src, ROOT / (tool + "-files"))
        # Vercel moves production at deploy time only with auto-assignment on, which is off
        # after a rollback (case pinned-vercel starts in that state) and with --skip-domain.
        pinned = (ROOT / "vercel.pinned").exists() or (
            CASE == "pinned-vercel" and not (ROOT / "vercel.promoted").exists()
        )
        if tool == "netlify" or ("--skip-domain" not in args and not pinned):
            pointer.write_text(tool[0] + "-new")
        if CASE == "unknown-" + tool:
            print("{}")
            return
        if tool == "vercel":
            # Vercel CLI 68.9.0 prints this JSON object on stdout when stdout is not a TTY
            # (captured from a real preview deploy on 2026-12-19); the human lines go to stderr.
            receipt = {
                "status": "ok",
                "deployment": {
                    "id": "dpl_new",
                    "url": "https://new.vercel.app",
                    "readyState": "READY",
                    "target": "production",
                },
                "message": "Deployment new.vercel.app ready.",
            }
            print(json.dumps(receipt, indent=2))
            sys.exit(int(CASE == "failed-vercel"))
        print('{"deploy_id":"n-new"}' if "--json" in args else "Published")
        sys.exit(int(CASE in {"late-failure", "lost-site"}))
    else:
        sys.exit(3)


if __name__ == "__main__":
    cli(Path(sys.argv[0]).name, sys.argv[1:])
