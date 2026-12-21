"""Only offsets and relative names should survive the search."""

import json
import os
from hashlib import sha256
from pathlib import Path

import pytest

from services.workshop import residue

FIRST = b"earlier drawing!" * 256
SECOND = b"second fragment!" * 256
TAIL = b"last short piece"
PICTURE = FIRST + SECOND + TAIL


def test_whole_and_partial_blocks_at_every_offset(tmp_path, capsys):
    assert len(FIRST) == len(SECOND) == 4096
    (tmp_path / "copy").write_bytes(PICTURE)
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested/one").write_bytes(b"x" * 512 + SECOND + b"x")
    (tmp_path / "mixed").write_bytes(b"x" * 65533 + PICTURE + b"!")
    (tmp_path / "tail").write_bytes(TAIL)
    (tmp_path / "different").write_bytes(FIRST[:-1] + b"x")
    [result] = residue.scan(PICTURE, [tmp_path])
    assert result["files"] == 5 and result["unreadable"] == 0
    assert result["whole"] == ["copy"]
    assert sorted(result["blocks"]) == sorted(
        [
            ("copy", 0, 0),
            ("copy", 4096, 4096),
            ("copy", 8192, 8192),
            ("nested/one", 512, 4096),
            ("mixed", 65533, 0),
            ("mixed", 69629, 4096),
            ("mixed", 73725, 8192),
            ("tail", 0, 8192),
        ]
    )
    saved = json.dumps(result)
    assert str(tmp_path) not in saved and "earlier drawing" not in saved
    assert sha256(PICTURE).hexdigest() not in saved
    assert capsys.readouterr() == ("", "")


def test_short_drawing_overlaps_and_multiple_roots(tmp_path):
    (tmp_path / "one").write_bytes(b"ababa")
    empty = tmp_path / "empty"
    empty.mkdir()
    first, second = residue.scan(b"aba", [tmp_path, empty])
    assert first["blocks"] == [("one", 0, 0), ("one", 2, 0)]
    assert second["files"] == 0 and not second["missing"]
    with pytest.raises(ValueError):
        residue.scan(b"", [tmp_path])


def test_skips_links_and_special_files_and_counts_errors(tmp_path, monkeypatch):
    root = tmp_path / "room"
    root.mkdir()
    outside = tmp_path / "other"
    outside.mkdir()
    (outside / "copy").write_bytes(PICTURE)
    (root / "link").symlink_to(outside / "copy")
    (root / "folder").symlink_to(outside)
    (root / "loop").symlink_to(root)
    os.mkfifo(root / "fifo")
    (root / "blocked").write_bytes(PICTURE)
    (root / "allowed").write_bytes(PICTURE)
    (root / "denied").mkdir()
    original = os.open

    def deny(path, *args, **kwargs):
        if Path(path).name in {"blocked", "denied"}:
            raise PermissionError
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", deny)
    good, link, gone = residue.scan(PICTURE, [root, root / "folder", tmp_path / "gone"])
    assert good["whole"] == ["allowed"] and good["unreadable"] == 2
    assert link["unreadable"] and not link["whole"]
    assert gone["missing"] and not gone["files"]


def test_control_checks_both_detectors_and_removes_copy(tmp_path, monkeypatch):
    (tmp_path / "unrelated").write_bytes(PICTURE)
    assert residue.control(PICTURE, tmp_path) == {"whole": 1, "blocks": 3}
    original = residue.scan
    for key in ("whole", "blocks"):

        def miss(data, roots, key=key):
            [result] = original(data, roots)
            result[key] = [hit for hit in result[key] if "unrelated" in hit]
            return [result]

        monkeypatch.setattr(residue, "scan", miss)
        with pytest.raises(RuntimeError):
            residue.control(PICTURE, tmp_path)
    assert list(tmp_path.iterdir()) == [tmp_path / "unrelated"]
