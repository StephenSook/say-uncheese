"""Look for exact picture bytes without recording file contents or digests."""

import os
import stat
from hashlib import sha256
from tempfile import NamedTemporaryFile

BLOCK = 4096


def _file(stream, name, whole, blocks, result):
    digest = sha256()
    offset = 0
    carry = b""
    while chunk := stream.read(65536):
        digest.update(chunk)
        window = carry + chunk
        base = offset - len(carry)
        for prefix, size, expected, source in blocks:
            # Slide by one byte. bytes.find skips impossible starts in C, so even
            # a copy after a one-byte header is checked. Confirm with SHA-256.
            start = max(0, len(carry) - size + 1)
            while (pos := window.find(prefix, start)) >= 0 and pos + size <= len(window):
                if sha256(window[pos : pos + size]).digest() == expected:
                    result["blocks"].append((name, base + pos, source))
                start = pos + 1
        offset += len(chunk)
        carry = window[1 - BLOCK :]
    if digest.digest() == whole:
        result["whole"].append(name)
    result["files"] += 1


_DIRECTORY = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY


def _walk(directory, prefix, whole, blocks, result):
    # Resolve one entry at a time against its open parent. A replaced directory
    # cannot redirect the next open through a link.
    for entry in sorted(os.listdir(directory)):
        name = prefix + entry
        try:
            mode = os.stat(entry, dir_fd=directory, follow_symlinks=False).st_mode
            if stat.S_ISDIR(mode):
                child = os.open(entry, _DIRECTORY, dir_fd=directory)
                try:
                    _walk(child, name + "/", whole, blocks, result)
                finally:
                    os.close(child)
            elif stat.S_ISREG(mode):
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                fd = os.open(entry, flags, dir_fd=directory)
                with os.fdopen(fd, "rb") as stream:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        raise OSError("File changed during scan")
                    _file(stream, name, whole, blocks, result)
        except OSError:
            result["unreadable"] += 1


def scan(picture, roots):
    """Return one report per root. Block hits give path, file offset and picture offset.

    The last block is checked at its actual length, even for a small drawing.
    A missing root is distinct from a directory we could not read.
    """
    if not picture:
        raise ValueError("Expected a nonempty drawing")
    whole = sha256(picture).digest()
    blocks = []
    for offset in range(0, len(picture), BLOCK):
        part = picture[offset : offset + BLOCK]
        blocks.append((part[:16], len(part), sha256(part).digest(), offset))
    reports = []
    for root in roots:
        result = dict(files=0, unreadable=0, missing=False, whole=[], blocks=[])
        reports.append(result)
        try:
            directory = os.open(root, _DIRECTORY)
        except FileNotFoundError:
            result["missing"] = True
        except OSError:
            result["unreadable"] += 1
        else:
            try:
                _walk(directory, "", whole, blocks, result)
            except OSError:
                result["unreadable"] += 1
            finally:
                os.close(directory)
    return reports


def control(picture, root):
    """Require the exact planted path and every aligned source offset."""
    with NamedTemporaryFile(dir=root, delete_on_close=False) as planted:
        planted.write(picture)
        planted.close()
        name = os.path.basename(planted.name)
        [report] = scan(picture, [root])
        expected = {(name, pos, pos) for pos in range(0, len(picture), BLOCK)}
        if (
            report["unreadable"]
            or name not in report["whole"]
            or not expected.issubset(report["blocks"])
        ):
            raise RuntimeError("Planted drawing was not fully detected")
        return {"whole": 1, "blocks": len(expected)}
