"""Exercise startup cleanup in a private tree, without a gateway."""

import os
import sys

import pytest

from services.broker import gateway


@pytest.fixture
def proc(tmp_path):
    root = tmp_path / "proc"
    (root / "42/fd").mkdir(parents=True)
    (root / "42/cwd").symlink_to(tmp_path)
    return root


def test_sweep_removes_read_only_state(tmp_path, proc, capsys, caplog):
    room = tmp_path / "su.a0_b9xyz"
    outbound = room / "home/.openclaw-owner/media/outbound"
    outbound.mkdir(parents=True)
    card = outbound / "first.png"
    card.write_bytes(b"private")
    card.chmod(0o444)
    outbound.chmod(0o555)
    outbound.parent.chmod(0o555)
    assert gateway.sweep_stale_state(tmp_path, proc_root=proc) == 1
    assert not room.exists()
    assert capsys.readouterr() == ("", "")
    assert not caplog.records


def test_sweep_only_direct_real_state_directories(tmp_path, proc):
    target = tmp_path / "outside/su.abcdefgh"
    target.mkdir(parents=True)
    (target / "keep").touch()
    link = tmp_path / "su.abcdefgh"
    link.symlink_to(target)
    regular = tmp_path / "su.12345678"
    regular.write_bytes(b"keep")
    names = [
        "su-core.abcdefgh",
        "su.abc",
        "su.abcdefghi",
        "xsu.abcdefgh",
        "su.abcdefgZ",
        "su.abcdefg-",
        "su.abcdefgé",
        "su.abcdefgh\n",
        "suXabcdefgh",
    ]
    for name in names:
        (tmp_path / name).mkdir()
    valid = tmp_path / "su.________"
    valid.mkdir()
    assert gateway.sweep_stale_state(tmp_path, proc_root=proc) == 1
    assert not valid.exists()
    assert link.is_symlink() and (target / "keep").is_file()
    assert regular.read_bytes() == b"keep"
    assert all((tmp_path / name).is_dir() for name in names)


def test_sweep_checks_owner(tmp_path, proc):
    room = tmp_path / "su.abcdefgh"
    room.mkdir()
    assert gateway.sweep_stale_state(tmp_path, uid=os.getuid() + 1, proc_root=proc) == 0
    assert room.is_dir()
    assert gateway.sweep_stale_state(tmp_path, uid=os.getuid(), proc_root=proc) == 1


@pytest.mark.parametrize("link", ["cwd", "root", "fd/7"])
def test_sweep_keeps_busy_room(tmp_path, proc, link):
    room = tmp_path / "su.abcdefgh"
    home = room / "home"
    home.mkdir(parents=True)
    card = home / "first.png"
    card.touch()
    (proc / "99/fd").mkdir(parents=True)
    (proc / "99" / link).symlink_to({"cwd": home, "root": room, "fd/7": card}[link])
    stale = tmp_path / "su.abcd1234"
    stale.mkdir()
    (proc / "42/fd/3").symlink_to(tmp_path / "su.abcd1234_more")
    assert gateway.sweep_stale_state(tmp_path, proc_root=proc) == 1
    assert card.exists() and not stale.exists()


def test_sweep_skips_inaccessible_process_links(tmp_path, proc, monkeypatch):
    room = tmp_path / "su.abcdefgh"
    room.mkdir()
    (proc / "88").mkdir()  # Missing links and fd directory, like an exiting process.
    readlink = os.readlink

    def deny(path, **kwargs):
        if path == proc / "42/root":
            raise PermissionError
        return readlink(path, **kwargs)

    monkeypatch.setattr(os, "readlink", deny)
    assert gateway.sweep_stale_state(tmp_path, proc_root=proc) == 1
    assert not room.exists()


def test_sweep_keeps_replacement_during_proc_scan(tmp_path, proc, monkeypatch):
    room = tmp_path / "su.abcdefgh"
    room.mkdir()
    original = tmp_path / "original"
    readlink = os.readlink

    def replace(path, **kwargs):
        if not original.exists():
            room.rename(original)
            room.mkdir()
        return readlink(path, **kwargs)

    monkeypatch.setattr(os, "readlink", replace)
    assert gateway.sweep_stale_state(tmp_path, proc_root=proc) == 0
    assert original.is_dir() and room.is_dir()


def test_sweep_without_proc_keeps_state(tmp_path):
    room = tmp_path / "su.abcdefgh"
    room.mkdir()
    assert gateway.sweep_stale_state(tmp_path, proc_root=tmp_path / "absent") == 0
    assert room.is_dir()


def test_sweep_with_unmounted_proc_keeps_state(tmp_path):
    room = tmp_path / "su.abcdefgh"
    room.mkdir()
    proc = tmp_path / "proc"
    proc.mkdir()
    assert gateway.sweep_stale_state(tmp_path, proc_root=proc) == 0
    assert room.is_dir()


def test_sweep_keeps_open_file_on_linux(tmp_path):
    if sys.platform != "linux":
        if os.environ.get("CI"):
            pytest.fail("The worker state check requires Linux in CI.")
        pytest.skip("Real /proc file descriptors require Linux.")
    room = tmp_path / "su.abcdefgh"
    room.mkdir()
    with (room / "first.png").open("wb"):
        assert gateway.sweep_stale_state(tmp_path) == 0
        assert room.is_dir()
    assert gateway.sweep_stale_state(tmp_path) == 1
    assert not room.exists()


def test_sweep_continues_after_error(tmp_path, proc, monkeypatch, capsys, caplog):
    rooms = [tmp_path / name for name in ("su.abcdefgh", "su.12345678")]
    for room in rooms:
        room.mkdir()
    remove = gateway._remove_tree
    attempts = []

    def fail_first(path):
        attempts.append(path)
        if len(attempts) == 1:
            raise PermissionError(str(path))
        remove(path)

    monkeypatch.setattr(gateway, "_remove_tree", fail_first)
    assert gateway.sweep_stale_state(tmp_path, proc_root=proc) == 1
    assert set(attempts) == set(rooms)
    assert attempts[0].is_dir() and not attempts[1].exists()
    assert capsys.readouterr() == ("", "")
    assert not caplog.records
