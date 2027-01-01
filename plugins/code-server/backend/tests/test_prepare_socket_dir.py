"""Tests for the boot-time socket-directory helper.

The helper runs as ExecStartPre (as root) of code-server@<user>.service, i.e.
before any Cockpit/plugin call, and it creates directories whose *names* an
unprivileged user can influence:

    /run/code-server            (root-owned parent)
    /run/code-server/<uid>      (0700, owned by that user)

Because it runs as root, every path component must be handled without ever
following a symlink (CWE-59): a planted ``<uid> -> /etc`` symlink must make the
helper fail closed, never chmod/chown the target.

The tests use real directories under tmp_path (never the real /run) and mock
only the ownership syscalls, which cannot be exercised as a normal user.
"""

import errno
import os
import pwd
import stat
from pathlib import Path

import pytest
from unittest.mock import patch

from backend import prepare_socket_dir as psd
from backend.config_manager import UserResolutionError

FAKE_USER = "nils"
FAKE_UID = 1234
FAKE_GID = 1234
GUESSED_UID = 1000


def _fake_pw(name=FAKE_USER, uid=FAKE_UID, gid=FAKE_GID):
    return pwd.struct_passwd((name, "x", uid, gid, "Test User", f"/home/{name}", "/bin/bash"))


def _run_against(run_dir, mock_fchown=None, mock_fchmod=None, instance=FAKE_USER, pw=None, uid=FAKE_UID):
    """Invoke main() with RUN_DIR redirected and only ownership calls mocked."""
    patches = [
        patch.object(psd, "RUN_DIR", str(run_dir)),
        patch("pwd.getpwnam", return_value=pw or _fake_pw()),
        patch.object(psd, "get_user_uid", return_value=uid),
    ]
    if mock_fchown is not None:
        patches.append(patch("os.fchown", side_effect=mock_fchown))
    if mock_fchmod is not None:
        patches.append(patch("os.fchmod", side_effect=mock_fchmod))
    for p in patches:
        p.start()
    try:
        return psd.main([instance])
    finally:
        for p in reversed(patches):
            p.stop()


def test_creates_parent_and_user_dir_with_mode_and_owner(tmp_path, capsys):
    run_dir = tmp_path / "code-server"
    user_dir = run_dir / str(FAKE_UID)

    with patch("os.fchown") as mock_fchown, patch("os.fchmod") as mock_fchmod:
        rc = _run_against(run_dir)

    assert rc == 0
    assert stat.S_IMODE(run_dir.stat().st_mode) == 0o755
    assert stat.S_IMODE(user_dir.stat().st_mode) == 0o700
    # Ownership is applied to the directory descriptor, never through a path.
    assert [c.args[1:] for c in mock_fchown.call_args_list] == [(0, 0), (FAKE_UID, FAKE_GID)]
    assert [c.args[1] for c in mock_fchmod.call_args_list] == [0o755, 0o700]

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_second_run_is_idempotent(tmp_path, capsys):
    run_dir = tmp_path / "code-server"
    user_dir = run_dir / str(FAKE_UID)

    with patch("os.fchown") as mock_fchown:
        assert _run_against(run_dir) == 0
        assert _run_against(run_dir) == 0

    assert stat.S_IMODE(run_dir.stat().st_mode) == 0o755
    assert stat.S_IMODE(user_dir.stat().st_mode) == 0o700
    # Ownership is (re)asserted on every run, which is what makes this idempotent.
    assert mock_fchown.call_count == 4

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_wrong_mode_of_existing_dirs_is_corrected(tmp_path):
    run_dir = tmp_path / "code-server"
    user_dir = run_dir / str(FAKE_UID)
    user_dir.mkdir(parents=True)
    os.chmod(run_dir, 0o777)
    os.chmod(user_dir, 0o777)

    with patch("os.fchown") as mock_fchown:
        assert _run_against(run_dir) == 0

    assert stat.S_IMODE(run_dir.stat().st_mode) == 0o755
    assert stat.S_IMODE(user_dir.stat().st_mode) == 0o700
    assert [c.args[1:] for c in mock_fchown.call_args_list] == [(0, 0), (FAKE_UID, FAKE_GID)]


def test_symlinked_user_dir_fails_closed_and_target_is_untouched(tmp_path, capsys):
    """CWE-59: '<uid> -> /etc' planted while the dir is missing must be refused."""
    run_dir = tmp_path / "code-server"
    run_dir.mkdir()
    os.chmod(run_dir, 0o755)
    target = tmp_path / "etc-like"
    target.mkdir()
    os.chmod(target, 0o755)
    before = target.stat()
    link = run_dir / str(FAKE_UID)
    link.symlink_to(target, target_is_directory=True)

    with patch("os.fchown") as mock_fchown, patch("os.fchmod") as mock_fchmod, \
         patch("os.chown") as mock_chown, patch("os.chmod") as mock_chmod:
        rc = _run_against(run_dir)

    assert rc != 0
    err = capsys.readouterr().err
    assert str(FAKE_UID) in err
    assert "symlink" in err.lower()

    # Nothing followed the symlink: only the (real, root-owned) parent was fixed.
    assert [c.args[1:] for c in mock_fchown.call_args_list] == [(0, 0)]
    assert [c.args[1] for c in mock_fchmod.call_args_list] == [0o755]
    assert not mock_chown.called
    assert not mock_chmod.called

    after = target.stat()
    assert stat.S_IMODE(after.st_mode) == 0o755
    assert (after.st_uid, after.st_gid) == (before.st_uid, before.st_gid)
    assert link.is_symlink()


def test_symlinked_run_dir_fails_closed_and_target_is_untouched(tmp_path, capsys):
    """The parent itself must not be swapped for a symlink either."""
    target = tmp_path / "etc-like"
    target.mkdir()
    os.chmod(target, 0o755)
    before = target.stat()
    run_dir = tmp_path / "code-server"
    run_dir.symlink_to(target, target_is_directory=True)

    with patch("os.fchown") as mock_fchown, patch("os.fchmod") as mock_fchmod:
        rc = _run_against(run_dir)

    assert rc != 0
    err = capsys.readouterr().err
    assert str(run_dir) in err  # the message names the planted path
    assert "symlink" in err.lower()
    assert not mock_fchown.called
    assert not mock_fchmod.called
    after = target.stat()
    assert stat.S_IMODE(after.st_mode) == 0o755
    assert (after.st_uid, after.st_gid) == (before.st_uid, before.st_gid)


def test_non_directory_at_user_dir_path_fails_closed(tmp_path, capsys):
    run_dir = tmp_path / "code-server"
    run_dir.mkdir()
    planted = run_dir / str(FAKE_UID)
    planted.write_text("not a directory")

    with patch("os.fchown") as mock_fchown:
        rc = _run_against(run_dir)

    assert rc != 0
    err = capsys.readouterr().err
    assert str(FAKE_UID) in err
    assert planted.is_file()
    assert [c.args[1:] for c in mock_fchown.call_args_list] == [(0, 0)]


def test_unresolvable_user_exits_nonzero_and_creates_nothing(capsys):
    with patch("pwd.getpwnam", side_effect=KeyError("ghost")), \
         patch.object(psd, "get_user_uid") as mock_uid, \
         patch("os.mkdir") as mock_mkdir, \
         patch("os.fchown") as mock_fchown, \
         patch("os.fchmod") as mock_fchmod:
        rc = psd.main(["ghost"])

    assert rc != 0
    assert not mock_mkdir.called
    assert not mock_fchown.called
    assert not mock_fchmod.called
    # The plugin resolver is never consulted once passwd has no entry.
    assert not mock_uid.called

    err = capsys.readouterr().err
    assert "ghost" in err
    # Never fall back to the historical uid-1000 default.
    assert str(GUESSED_UID) not in err


def test_resolver_error_exits_nonzero_and_creates_nothing(capsys):
    with patch("pwd.getpwnam", return_value=_fake_pw("ghost")), \
         patch.object(psd, "get_user_uid", side_effect=UserResolutionError("cannot resolve ghost")), \
         patch("os.mkdir") as mock_mkdir:
        rc = psd.main(["ghost"])

    assert rc != 0
    assert not mock_mkdir.called
    assert "cannot resolve ghost" in capsys.readouterr().err


def test_uid_disagreement_is_refused(capsys):
    """The resolver cross-check must veto the 'root' instance resolution mismatch.

    For ordinary names resolve_username() returns the argument verbatim, so this
    only has teeth when the resolver would substitute another account (notably
    %i=root with PAM_USER/SUDO_USER/COCKPIT_USER/LOGNAME pointing elsewhere):
    then preparing either directory would be a guess, so fail closed.
    """
    with patch("pwd.getpwnam", return_value=_fake_pw()), \
         patch.object(psd, "get_user_uid", return_value=GUESSED_UID), \
         patch("os.mkdir") as mock_mkdir:
        rc = psd.main([FAKE_USER])

    assert rc != 0
    assert not mock_mkdir.called
    err = capsys.readouterr().err
    assert FAKE_USER in err
    assert str(GUESSED_UID) in err


def test_root_instance_maps_to_uid_zero(tmp_path):
    run_dir = tmp_path / "code-server"

    with patch("os.fchown") as mock_fchown, patch("os.fchmod"):
        rc = _run_against(run_dir, instance="root", pw=_fake_pw("root", 0, 0), uid=0)

    assert rc == 0
    assert (run_dir / "0").is_dir()
    assert [c.args[1:] for c in mock_fchown.call_args_list] == [(0, 0), (0, 0)]


def test_mkdir_failure_exits_nonzero_with_reason(tmp_path, capsys):
    readonly_parent = tmp_path / "ro"
    readonly_parent.mkdir()
    os.chmod(readonly_parent, 0o500)
    run_dir = readonly_parent / "code-server"

    rc = _run_against(run_dir)

    assert rc != 0
    err = capsys.readouterr().err
    assert "code-server" in err
    assert "Permission denied" in err or "denied" in err.lower()


def test_owner_or_mode_failure_exits_nonzero_with_reason(tmp_path, capsys):
    run_dir = tmp_path / "code-server"

    def boom(fd, uid, gid):
        raise PermissionError(errno.EPERM, "Operation not permitted")

    rc = _run_against(run_dir, mock_fchown=boom)

    assert rc != 0
    err = capsys.readouterr().err
    assert "Operation not permitted" in err


@pytest.mark.parametrize("argv", [[], ["nils", "extra"]])
def test_wrong_arity_never_touches_the_filesystem(argv, capsys):
    with patch("os.mkdir") as mock_mkdir, patch("os.fchown") as mock_fchown:
        rc = psd.main(argv)

    assert rc != 0
    assert not mock_mkdir.called
    assert not mock_fchown.called
    assert "user" in capsys.readouterr().err.lower()


@pytest.mark.parametrize("instance", ["", "   "])
def test_blank_instance_name_is_a_usage_error(instance, capsys):
    with patch("os.mkdir") as mock_mkdir:
        rc = psd.main([instance])

    assert rc != 0
    assert not mock_mkdir.called
    assert "user" in capsys.readouterr().err.lower()


def test_module_also_loads_outside_a_package():
    """systemd runs the file directly: no package context, absolute imports."""
    import importlib
    import sys

    backend_dir = str(Path(__file__).resolve().parents[1])
    assert os.path.isdir(backend_dir)
    sys.modules.pop("prepare_socket_dir", None)

    standalone = importlib.import_module("prepare_socket_dir")

    assert standalone.RUN_DIR == psd.RUN_DIR
    assert standalone.USER_DIR_MODE == 0o700
    assert standalone.get_user_uid is not None
