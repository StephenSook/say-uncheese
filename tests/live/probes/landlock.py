"""Compare file creation at the same paths in two disposable containers."""

import errno
import json
import os
from tempfile import NamedTemporaryFile

# /var/tmp and /dev/shm are writable by everyone in a plain container but are not in the
# helper policy's read_write list, so only Landlock can refuse them there.
PATHS = ("/sandbox", "/tmp", "/var/tmp", "/dev/shm", "/etc", "/usr", "/home", "/")


def write(directory):
    try:
        handle = NamedTemporaryFile(dir=directory, prefix=".write-control-")
    except OSError as exc:
        denied = exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS)
        return {
            "observed": "denied" if denied else "error",
            "detail": errno.errorcode.get(exc.errno, "OSError"),
        }
    # Once creation succeeds, even a cleanup failure cannot count as a denial.
    try:
        with handle as output:
            output.write(b"test")
            output.flush()
    except OSError as exc:
        return {"observed": "error", "detail": errno.errorcode.get(exc.errno, "OSError")}
    return {"observed": "allowed", "detail": "wrote"}


if __name__ == "__main__":
    print(
        json.dumps(
            {
                "uid": os.geteuid(),
                "gid": os.getegid(),
                "writes": {path: write(path) for path in PATHS},
            }
        )
    )
