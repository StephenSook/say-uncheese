#!/usr/bin/env bash
# Rotate the operator credential. Give the service only the digest via LoadCredential.
set -euo pipefail
umask 077
exec python3 -I -B - <<'PY'
import os
import secrets
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

if os.geteuid() != 0:
    raise SystemExit(1)

folder = Path("/etc/say-uncheese/credentials")
folder.mkdir(parents=True, mode=0o700, exist_ok=True)
if folder.is_symlink() or folder.stat().st_uid != os.getuid() or folder.stat().st_mode & 0o077:
    raise SystemExit(1)

token = secrets.token_urlsafe(48).encode("ascii")
digest = sha256(token).hexdigest().encode("ascii")
with TemporaryDirectory(dir=folder) as stage:
    for name, data in (("owner-token", token), ("owner-token.sha256", digest)):
        with (Path(stage) / name).open("xb") as output:
            os.fchown(output.fileno(), 0, 0)
            os.fchmod(output.fileno(), 0o600)
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
    for name in ("owner-token", "owner-token.sha256"):
        (Path(stage) / name).replace(folder / name)
print("owner token written")
PY
