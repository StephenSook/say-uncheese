"""Helpers for the pinned OpenShell plugin install in provision.sh.

sri <file>            print the file's sha512 integrity string, as npm writes it
tree <dir>            print a sha256 digest of every path, file body and link target under dir
swap <target> <link>  point link at target with one rename; a real folder at link is kept
                      beside target under the name openshell-unmanaged-<random>
"""

import base64
import hashlib
import os
import secrets
import stat
import sys


def sri(path):
    digest = hashlib.sha512()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return "sha512-" + base64.b64encode(digest.digest()).decode()


def _field(digest, value):
    data = value.encode("utf-8", "surrogateescape")
    digest.update(len(data).to_bytes(8, "big"))
    digest.update(data)


def tree(root):
    """Digest the tree under root (the folder a link points at), skipping only .tree."""
    root = os.path.realpath(root)
    if not os.path.isdir(root):
        raise SystemExit(f"plugin_tree: {root} is not a folder")
    rows = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in dirnames + filenames:
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, root)
            if rel == ".tree":
                continue
            mode = os.lstat(path).st_mode
            if stat.S_ISLNK(mode):
                rows.append(("link", rel, os.readlink(path)))
            elif stat.S_ISDIR(mode):
                rows.append(("dir", rel, ""))
            elif stat.S_ISREG(mode):
                body = hashlib.sha256()
                with open(path, "rb") as f:
                    for chunk in iter(lambda: f.read(1 << 20), b""):
                        body.update(chunk)
                rows.append(("file", rel, f"{mode & 0o777:o}:{body.hexdigest()}"))
            else:
                raise SystemExit(f"plugin_tree: {rel} is not a file, folder or link")
    digest = hashlib.sha256()
    for row in sorted(rows):
        for value in row:
            _field(digest, value)
    return digest.hexdigest()


def swap(target, link):
    target = os.path.abspath(target)
    parent = os.path.dirname(target)
    if not os.path.isdir(target):
        raise SystemExit(f"plugin_tree: {target} is not a folder")
    temp = os.path.join(parent, ".link." + secrets.token_hex(8))
    backup = None
    if os.path.lexists(link) and not os.path.islink(link):
        backup = os.path.join(parent, "openshell-unmanaged-" + secrets.token_hex(4))
        os.rename(link, backup)
    linked = False
    try:
        os.symlink(target, temp)
        linked = True
        os.replace(temp, link)
    except OSError as error:
        if backup:
            try:
                os.rename(backup, link)
            except OSError as restore:
                error.add_note(f"Could not restore {backup}: {restore}")
        if linked:
            try:
                os.unlink(temp)
            except OSError as cleanup:
                error.add_note(f"Could not remove {temp}: {cleanup}")
        raise


def main(argv):
    if len(argv) == 3 and argv[1] == "sri":
        print(sri(argv[2]))
    elif len(argv) == 3 and argv[1] == "tree":
        print(tree(argv[2]))
    elif len(argv) == 4 and argv[1] == "swap":
        swap(argv[2], argv[3])
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv)
