"""Tests for the shared symlink-proof runtime-directory helper.

`ensure_dir()` is the seam both root-side call sites (the boot ExecStartPre
helper and the plugin's service_manager) use, so its contract is tested
directly: create if missing, always re-assert mode/ownership on the directory
descriptor, and never follow a symlink (CWE-59).
"""

import errno
import os
import stat

import pytest
from unittest.mock import patch

from backend import runtime_dir
from backend.runtime_dir import UnsafePathError, ensure_dir


def test_creates_missing_directory_with_mode(tmp_path):
    target = tmp_path / "code-server"

    with patch("os.fchown") as mock_fchown:
        assert ensure_dir(str(target), 0o700, 1234, 1234) == str(target)

    assert target.is_dir()
    assert stat.S_IMODE(target.stat().st_mode) == 0o700
    assert [c.args[1:] for c in mock_fchown.call_args_list] == [(1234, 1234)]


def test_existing_directory_is_repaired(tmp_path):
    target = tmp_path / "code-server"
    target.mkdir()
    os.chmod(target, 0o777)

    with patch("os.fchown") as mock_fchown:
        ensure_dir(str(target), 0o700, 0, 0)

    assert stat.S_IMODE(target.stat().st_mode) == 0o700
    assert [c.args[1:] for c in mock_fchown.call_args_list] == [(0, 0)]


def test_symlink_is_refused_and_never_followed(tmp_path):
    target = tmp_path / "real-dir"
    target.mkdir()
    os.chmod(target, 0o755)
    link = tmp_path / "link"
    link.symlink_to(target, target_is_directory=True)

    with patch("os.fchown") as mock_fchown, patch("os.fchmod") as mock_fchmod, \
         patch("os.chown") as mock_chown, patch("os.chmod") as mock_chmod:
        with pytest.raises(UnsafePathError) as excinfo:
            ensure_dir(str(link), 0o700, 1234, 1234)

    assert "refusing" in str(excinfo.value)
    assert "symlink" in str(excinfo.value)
    assert not mock_fchown.called
    assert not mock_fchmod.called
    assert not mock_chown.called
    assert not mock_chmod.called
    assert stat.S_IMODE(target.stat().st_mode) == 0o755
    assert link.is_symlink()


def test_dangling_symlink_is_refused(tmp_path):
    link = tmp_path / "dangling"
    link.symlink_to(tmp_path / "does-not-exist")

    with pytest.raises(UnsafePathError):
        ensure_dir(str(link), 0o700, 0, 0)

    assert link.is_symlink()
    assert not (tmp_path / "does-not-exist").exists()


def test_regular_file_is_refused_untouched(tmp_path):
    target = tmp_path / "planted"
    target.write_text("not a dir")

    with pytest.raises(UnsafePathError):
        ensure_dir(str(target), 0o700, 0, 0)

    assert target.is_file()
    assert target.read_text() == "not a dir"


def test_mkdir_failure_is_reported(tmp_path):
    with pytest.raises(UnsafePathError) as excinfo:
        ensure_dir(str(tmp_path / "missing" / "parent"), 0o700, 0, 0)

    assert "cannot create" in str(excinfo.value)


def test_chmod_failure_is_reported(tmp_path):
    target = tmp_path / "code-server"

    with patch("os.fchmod", side_effect=PermissionError(errno.EPERM, "Operation not permitted")):
        with pytest.raises(UnsafePathError) as excinfo:
            ensure_dir(str(target), 0o700, 0, 0)

    assert "Operation not permitted" in str(excinfo.value)
    assert target.is_dir()


def test_chown_failure_is_reported(tmp_path):
    target = tmp_path / "code-server"

    with patch("os.fchown", side_effect=PermissionError(errno.EPERM, "Operation not permitted")):
        with pytest.raises(UnsafePathError) as excinfo:
            ensure_dir(str(target), 0o700, 9999, 9999)

    assert "Operation not permitted" in str(excinfo.value)


def test_descriptor_is_always_closed(tmp_path):
    target = tmp_path / "code-server"
    opened = []
    real_open = os.open

    def tracking_open(path, flags, *args, **kwargs):
        fd = real_open(path, flags, *args, **kwargs)
        opened.append(fd)
        return fd

    with patch("os.open", side_effect=tracking_open), patch("os.fchown"):
        ensure_dir(str(target), 0o700, 0, 0)

    assert opened
    for fd in opened:
        with pytest.raises(OSError):
            os.fstat(fd)


def test_guard_catches_non_directory_without_o_directory_support(tmp_path):
    """OPEN_FLAGS degrades to 0 via getattr() on platforms lacking O_DIRECTORY.

    The explicit S_ISDIR check is what still refuses a planted FIFO there, and it
    must do so without blocking on an open FIFO.
    """
    fifo = tmp_path / "planted-fifo"
    os.mkfifo(fifo)

    with patch.object(runtime_dir, "OPEN_FLAGS", os.O_RDONLY | os.O_NONBLOCK):
        with pytest.raises(UnsafePathError) as excinfo:
            ensure_dir(str(fifo), 0o700, 0, 0)

    assert "not a directory" in str(excinfo.value)
    assert stat.S_ISFIFO(os.lstat(fifo).st_mode)
