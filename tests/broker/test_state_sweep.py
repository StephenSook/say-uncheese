"""Exercise startup cleanup in a private tree, without a gateway."""

import errno
import os
import sys
import time

import pytest

from services.broker import gateway

DEFAULT_MIN_AGE = gateway.STATE_MIN_AGE


@pytest.fixture(autouse=True)
def no_age_limit(monkeypatch):
    # Folders made by a test are seconds old; the age limit has its own test below.
    monkeypatch.setattr(gateway, "STATE_MIN_AGE", 0.0)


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
    # Process 42 runs as this user. Hidden links mean its use is unknown: keep every room.
    assert gateway.sweep_stale_state(tmp_path, proc_root=proc) == 0
    assert room.is_dir()


@pytest.mark.parametrize("hidden", ["root", "fd"])
def test_sweep_ignores_hidden_links_of_another_user(tmp_path, proc, monkeypatch, hidden):
    room = tmp_path / "su.abcdefgh"
    room.mkdir()
    (proc / "43/fd").mkdir(parents=True)
    (proc / "43/cwd").symlink_to(tmp_path)
    readlink, lstat, iterdir = os.readlink, os.lstat, type(proc).iterdir

    def other(path, *args, **kwargs):
        info = lstat(path, *args, **kwargs)
        if os.fspath(path) == os.fspath(proc / "43"):
            return os.stat_result((info.st_mode, 0, 0, 0, os.getuid() + 1, 0, 0, 0, 0, 0))
        return info

    def deny(path, **kwargs):
        if hidden == "root" and path == proc / "43/root":
            raise PermissionError
        return readlink(path, **kwargs)

    def listing(self):
        if hidden == "fd" and self == proc / "43/fd":
            raise PermissionError
        return iterdir(self)

    monkeypatch.setattr(os, "lstat", other)
    monkeypatch.setattr(os, "readlink", deny)
    monkeypatch.setattr(type(proc), "iterdir", listing)
    assert gateway.sweep_stale_state(tmp_path, proc_root=proc) == 1
    assert not room.exists()


def test_sweep_keeps_state_when_own_fd_list_is_hidden(tmp_path, proc, monkeypatch):
    room = tmp_path / "su.abcdefgh"
    room.mkdir()
    iterdir = type(proc).iterdir

    def listing(self):
        if self == proc / "42/fd":
            raise PermissionError
        return iterdir(self)

    monkeypatch.setattr(type(proc), "iterdir", listing)
    assert gateway.sweep_stale_state(tmp_path, proc_root=proc) == 0
    assert room.is_dir()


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


def test_sweep_with_unreadable_proc_keeps_state(tmp_path):
    room = tmp_path / "su.abcdefgh"
    room.mkdir()
    proc = tmp_path / "proc"
    (proc / "42").mkdir(parents=True)
    proc.chmod(0)
    try:
        assert gateway.sweep_stale_state(tmp_path, proc_root=proc) == 0
    finally:
        proc.chmod(0o700)
    assert room.is_dir()


def test_sweep_refuses_a_linked_root(tmp_path, proc):
    real = tmp_path / "real"
    (real / "su.abcdefgh").mkdir(parents=True)
    link = tmp_path / "link"
    link.symlink_to(real)
    assert gateway.sweep_stale_state(link, proc_root=proc) == 0
    assert (real / "su.abcdefgh").is_dir()


def test_recovery_after_the_sweep_removed_the_home(tmp_path, monkeypatch):
    from services.broker import openclaw_profile

    monkeypatch.setattr(gateway, "STATE_ROOT", tmp_path)
    marker = tmp_path / "evidence" / "chat-su.abcdefgh.123"
    marker.parent.mkdir()
    marker.write_text("")
    openclaw_profile.remove_sessions(marker)
    assert not marker.exists()


def test_sweep_keeps_open_file_on_linux(tmp_path):
    if sys.platform != "linux":
        if os.environ.get("CI"):
            pytest.fail("The worker state check requires Linux in CI.")
        pytest.skip("Real /proc file descriptors require Linux.")
    import subprocess

    room = tmp_path / "su.abcdefgh"
    room.mkdir()
    # Real kernel cwd and fd links, but only for processes this test controls: a
    # shared runner can run other processes of this user whose links are hidden,
    # and the sweep rightly removes nothing then.
    view = tmp_path / "procview"
    view.mkdir()
    (view / str(os.getpid())).symlink_to(f"/proc/{os.getpid()}")
    with (room / "first.png").open("wb"):
        assert gateway.sweep_stale_state(tmp_path, proc_root=view) == 0
        assert gateway.sweep_stale_state(tmp_path) == 0
        assert room.is_dir()
    child = subprocess.Popen(["sleep", "60"], cwd=room)
    try:
        (view / str(child.pid)).symlink_to(f"/proc/{child.pid}")
        assert gateway.sweep_stale_state(tmp_path, proc_root=view) == 0
        assert room.is_dir()
    finally:
        child.kill()
        child.wait()
    (view / str(child.pid)).unlink()
    assert gateway.sweep_stale_state(tmp_path, proc_root=view) == 1
    assert not room.exists()


def test_reserved_home_is_held_open_until_stop(tmp_path, monkeypatch):
    # A home reserved before grant has no process inside it yet. The gateway holds
    # the folder open, so a start-up sweep in another worker of this user keeps it.
    monkeypatch.setattr(gateway, "STATE_ROOT", tmp_path)
    gw = gateway.Gateway(prefix=tmp_path)
    state = gw.reserve_home().parent
    handle = gw._state_handle
    assert os.path.samestat(os.fstat(handle), os.lstat(state))
    # Gateway and sandbox children never get the handle.
    assert not os.get_inheritable(handle)
    closed = []
    close = os.close
    monkeypatch.setattr(gateway.os, "close", lambda fd: (closed.append(fd), close(fd))[1])
    assert gw.stop()["state_removed"] is True
    # Removing the tree opens and closes its own handles first; ours goes last.
    assert closed[-1] == handle and closed.count(handle) == 1
    assert gw._state_handle is None
    assert not state.exists()


def test_failed_reservation_leaves_nothing_behind(tmp_path, monkeypatch):
    monkeypatch.setattr(gateway, "STATE_ROOT", tmp_path)
    gw = gateway.Gateway(prefix=tmp_path)
    opened, closed = [], []
    real_open, real_close = os.open, os.close

    def refuse(self, *args, **kwargs):
        raise PermissionError("no home")

    def record_open(*args, **kwargs):
        opened.append(real_open(*args, **kwargs))
        return opened[-1]

    def record_close(fd):
        closed.append(fd)
        real_close(fd)

    with monkeypatch.context() as patch:
        patch.setattr(gateway.os, "open", record_open)
        patch.setattr(gateway.os, "close", record_close)
        patch.setattr(gateway.Path, "mkdir", refuse)
        with pytest.raises(PermissionError):
            gw.reserve_home()
    assert len(opened) == 1 and closed == opened, "the reservation's handle was left open"
    assert gw.state is None and gw._state_handle is None and not gw._reserved
    assert not list(tmp_path.glob("su.*"))
    # The next reservation starts clean.
    home = gw.reserve_home()
    assert home.is_dir() and gw._state_handle is not None
    gw.stop()


def test_failed_reservation_without_free_handles(tmp_path, monkeypatch):
    # With no file handle left, the rollback must still remove the new empty folder.
    monkeypatch.setattr(gateway, "STATE_ROOT", tmp_path)
    gw = gateway.Gateway(prefix=tmp_path)

    def exhausted(*args, **kwargs):
        raise OSError(errno.EMFILE, "Too many open files")

    with monkeypatch.context() as patch:
        patch.setattr(gateway.os, "open", exhausted)
        with pytest.raises(OSError):
            gw.reserve_home()
    assert not list(tmp_path.glob("su.*"))
    assert gw.state is None and gw._state_handle is None and not gw._reserved


def test_sweep_keeps_a_folder_changed_in_the_last_minute(tmp_path, proc, monkeypatch):
    # A new home is briefly unheld between mkdtemp and its handle. Another worker's
    # sweep leaves any folder changed within the limit to a later start-up.
    assert DEFAULT_MIN_AGE >= 60
    monkeypatch.setattr(gateway, "STATE_MIN_AGE", DEFAULT_MIN_AGE)
    room = tmp_path / "su.abcdefgh"
    room.mkdir()
    assert gateway.sweep_stale_state(tmp_path, proc_root=proc) == 0
    assert room.is_dir()
    old = time.time() - DEFAULT_MIN_AGE - 1
    os.utime(room, (old, old))
    assert gateway.sweep_stale_state(tmp_path, proc_root=proc) == 1
    assert not room.exists()


def test_sweep_keeps_reserved_home_on_linux(tmp_path, monkeypatch):
    if sys.platform != "linux":
        if os.environ.get("CI"):
            pytest.fail("The worker state check requires Linux in CI.")
        pytest.skip("Real /proc file descriptors require Linux.")
    monkeypatch.setattr(gateway, "STATE_ROOT", tmp_path)
    view = tmp_path / "procview"
    view.mkdir()
    (view / str(os.getpid())).symlink_to(f"/proc/{os.getpid()}")
    gw = gateway.Gateway(prefix=tmp_path)
    home = gw.reserve_home()
    (home / "session.json").write_text("{}")
    assert gateway.sweep_stale_state(tmp_path, proc_root=view) == 0
    assert home.is_dir()
    # A crashed worker leaves no handle, so the same home is then stale.
    os.close(gw._state_handle)
    gw._state_handle = None
    assert gateway.sweep_stale_state(tmp_path, proc_root=view) == 1
    assert not home.parent.exists()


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
