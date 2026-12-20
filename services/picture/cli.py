"""Local commands shared by the picture and background origins."""

import argparse
import errno
import hashlib
import os
import secrets
import stat


def _read_asset(path, limit):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ValueError("Use a regular file instead of a symlink.") from exc
        raise
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Use a regular file.")
        if info.st_size > limit:
            raise ValueError("Reduce the file to max_bytes or fewer bytes.")
        # Bound the read even if the file grows after fstat. Origin.put checks again.
        return source.read(limit + 1)


def main(app_class, default_port):
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    put = commands.add_parser("put")
    put.add_argument("--root", required=True)
    put.add_argument("--asset-id", default="auto", help="Generate a random ID by default.")
    put.add_argument("--file", required=True)
    serve = commands.add_parser("serve", allow_abbrev=False)
    serve.add_argument("--root", required=True)
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=default_port)
    serve.add_argument("--allow-public-bind", action="store_true")
    # Both origins can be paced: the background download is the control transfer that
    # must keep running while the picture download is cut.
    serve.add_argument("--delay", type=float, default=argparse.SUPPRESS)
    serve.add_argument("--chunk-size", type=int, default=argparse.SUPPRESS)
    serve.add_argument("--max-transfer-seconds", type=float, default=argparse.SUPPRESS)
    serve.add_argument("--hold-seconds", type=float, default=argparse.SUPPRESS)
    args = parser.parse_args()

    try:
        if args.command == "put":
            if os.geteuid() != os.stat(args.root).st_uid:
                parser.error(
                    f"Run put as the owner of --root. Use sudo -u uncheese-{app_class.kind} "
                    f"/usr/bin/python3 -B -m services.{app_class.kind} put ..."
                )
            asset_id = args.asset_id
            if asset_id == "auto":
                asset_id = secrets.token_urlsafe(24)
                while app_class.kind == "picture" and not asset_id[0].isalnum():
                    asset_id = secrets.token_urlsafe(24)
            app = app_class(args.root)
            data = _read_asset(args.file, app.max_bytes)
            app.put(asset_id, data)
            print(f"put {asset_id} {hashlib.sha256(data).hexdigest()}")
            return

        if args.host not in {"127.0.0.1", "::1"} and not args.allow_public_bind:
            parser.error("Use a loopback address or pass --allow-public-bind.")
        if len(os.environ.get(app_class.token_env, "")) < 32:
            parser.error(f"Set {app_class.token_env} to at least 32 characters.")
        if not 0 <= args.port <= 65535:
            parser.error("Use a port between 0 and 65535.")
        pacing = {"delay", "chunk_size", "max_transfer_seconds", "hold_seconds"}
        options = {k: v for k, v in vars(args).items() if k in pacing}
        app_class(args.root, **options).serve(args.host, args.port)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
