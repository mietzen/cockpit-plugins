"""Tests for the boot-time socket-directory helper.

The helper runs as ExecStartPre of code-server@<user>.service (from our systemd
drop-in), i.e. before any Cockpit/plugin call. It must be fail-closed (never
guess a uid), quiet on success, and it must correct a pre-existing directory
with the wrong owner/mode.

Everything under /run is mocked or redirected into a tmp dir: the tests never
create real runtime directories.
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


def test_creates_parent_and_user_dir_with_mode_and_owner(capsys):
    with patch("pwd.getpwnam", return_value=_fake_pw()), \
         patch.object(psd, "get_user_uid", return_value=FAKE_UID), \
         patch("os.makedirs") as mock_makedirs, \
         patch("os.chmod") as mock_chmod, \
         patch("os.chown") as mock_chown:
        rc = psd.main([FAKE_USER])

    assert rc == 0
    mock_makedirs.assert_any_call(psd.RUN_DIR, mode=0o755, exist_ok=True)
    mock_makedirs.assert_any_call(f"{psd.RUN_DIR}/{FAKE_UID}", mode=0o700, exist_ok=True)
    mock_chmod.assert_any_call(psd.RUN_DIR, 0o755)
    mock_chmod.assert_any_call(f"{psd.RUN_DIR}/{FAKE_UID}", 0o700)
    mock_chown.assert_any_call(psd.RUN_DIR, 0, 0)
    mock_chown.assert_any_call(f"{psd.RUN_DIR}/{FAKE_UID}", FAKE_UID, FAKE_GID)

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_second_run_is_idempotent(tmp_path, capsys):
    run_dir = tmp_path / "code-server"

    with patch.object(psd, "RUN_DIR", str(run_dir)), \
         patch("pwd.getpwnam", return_value=_fake_pw()), \
         patch.object(psd, "get_user_uid", return_value=FAKE_UID), \
         patch("os.chown") as mock_chown:
        assert psd.main([FAKE_USER]) == 0
        assert psd.main([FAKE_USER]) == 0

    user_dir = run_dir / str(FAKE_UID)
    assert user_dir.is_dir()
    assert stat.S_IMODE(run_dir.stat().st_mode) == 0o755
    assert stat.S_IMODE(user_dir.stat().st_mode) == 0o700
    # Ownership is (re)asserted on every run, which is what makes this idempotent.
    assert mock_chown.call_count == 4

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def test_wrong_ownership_and_mode_of_existing_dirs_are_corrected(tmp_path):
    run_dir = tmp_path / "code-server"
    user_dir = run_dir / str(FAKE_UID)
    user_dir.mkdir(parents=True)
    os.chmod(run_dir, 0o1777)
    os.chmod(user_dir, 0o777)

    with patch.object(psd, "RUN_DIR", str(run_dir)), \
         patch("pwd.getpwnam", return_value=_fake_pw()), \
         patch.object(psd, "get_user_uid", return_value=FAKE_UID), \
         patch("os.chown") as mock_chown:
        assert psd.main([FAKE_USER]) == 0

    assert stat.S_IMODE(run_dir.stat().st_mode) == 0o755
    assert stat.S_IMODE(user_dir.stat().st_mode) == 0o700
    mock_chown.assert_any_call(str(run_dir), 0, 0)
    mock_chown.assert_any_call(str(user_dir), FAKE_UID, FAKE_GID)


def test_unresolvable_user_exits_nonzero_and_creates_nothing(capsys):
    with patch("pwd.getpwnam", side_effect=KeyError("ghost")), \
         patch.object(psd, "get_user_uid") as mock_uid, \
         patch("os.makedirs") as mock_makedirs, \
         patch("os.chmod") as mock_chmod, \
         patch("os.chown") as mock_chown:
        rc = psd.main(["ghost"])

    assert rc != 0
    assert not mock_makedirs.called
    assert not mock_chmod.called
    assert not mock_chown.called
    # The plugin resolver is never consulted once passwd has no entry.
    assert not mock_uid.called

    err = capsys.readouterr().err
    assert "ghost" in err
    # Never fall back to the historical uid-1000 default.
    assert str(GUESSED_UID) not in err


def test_resolver_error_exits_nonzero_and_creates_nothing(capsys):
    with patch("pwd.getpwnam", return_value=_fake_pw("ghost")), \
         patch.object(psd, "get_user_uid", side_effect=UserResolutionError("cannot resolve ghost")), \
         patch("os.makedirs") as mock_makedirs:
        rc = psd.main(["ghost"])

    assert rc != 0
    assert not mock_makedirs.called
    assert "cannot resolve ghost" in capsys.readouterr().err


def test_uid_disagreement_is_refused(capsys):
    """A resolver that disagrees with passwd must not pick a directory.

    get_user_uid() shares the plugin's single user normaliser; if it resolves a
    different account than the unit instance (%i), preparing either directory
    would be a guess - so fail closed instead.
    """
    with patch("pwd.getpwnam", return_value=_fake_pw()), \
         patch.object(psd, "get_user_uid", return_value=GUESSED_UID), \
         patch("os.makedirs") as mock_makedirs:
        rc = psd.main([FAKE_USER])

    assert rc != 0
    assert not mock_makedirs.called
    err = capsys.readouterr().err
    assert FAKE_USER in err
    assert str(GUESSED_UID) in err


def test_root_instance_maps_to_uid_zero(capsys):
    with patch("pwd.getpwnam", return_value=_fake_pw("root", 0, 0)), \
         patch.object(psd, "get_user_uid", return_value=0), \
         patch("os.makedirs") as mock_makedirs, \
         patch("os.chmod"), \
         patch("os.chown") as mock_chown:
        rc = psd.main(["root"])

    assert rc == 0
    mock_makedirs.assert_any_call(f"{psd.RUN_DIR}/0", mode=0o700, exist_ok=True)
    mock_chown.assert_any_call(f"{psd.RUN_DIR}/0", 0, 0)
    assert capsys.readouterr().err == ""


def test_mkdir_failure_exits_nonzero_with_reason(capsys):
    with patch("pwd.getpwnam", return_value=_fake_pw()), \
         patch.object(psd, "get_user_uid", return_value=FAKE_UID), \
         patch("os.makedirs", side_effect=PermissionError(errno.EACCES, "Permission denied")):
        rc = psd.main([FAKE_USER])

    assert rc != 0
    err = capsys.readouterr().err
    assert psd.RUN_DIR in err
    assert "Permission denied" in err


def test_chown_failure_exits_nonzero_with_reason(capsys):
    with patch("pwd.getpwnam", return_value=_fake_pw()), \
         patch.object(psd, "get_user_uid", return_value=FAKE_UID), \
         patch("os.makedirs"), \
         patch("os.chmod"), \
         patch("os.chown", side_effect=PermissionError(errno.EPERM, "Operation not permitted")):
        rc = psd.main([FAKE_USER])

    assert rc != 0
    err = capsys.readouterr().err
    assert psd.RUN_DIR in err
    assert "Operation not permitted" in err


@pytest.mark.parametrize("argv", [[], ["nils", "extra"]])
def test_wrong_arity_never_touches_the_filesystem(argv, capsys):
    with patch("os.makedirs") as mock_makedirs, patch("os.chown") as mock_chown:
        rc = psd.main(argv)

    assert rc != 0
    assert not mock_makedirs.called
    assert not mock_chown.called
    assert "user" in capsys.readouterr().err.lower()


@pytest.mark.parametrize("instance", ["", "   "])
def test_blank_instance_name_is_a_usage_error(instance, capsys):
    with patch("os.makedirs") as mock_makedirs:
        rc = psd.main([instance])

    assert rc != 0
    assert not mock_makedirs.called
    assert "user" in capsys.readouterr().err.lower()


def test_module_also_loads_outside_a_package():
    """systemd runs the file directly: no package context, absolute imports.

    /usr/libexec/cockpit-code-server/prepare_socket_dir.py is executed as a
    script, so ``from .config_manager import ...`` raises ImportError and the
    fallback import must work for the helper to run at boot at all.
    """
    import importlib
    import sys

    backend_dir = str(Path(__file__).resolve().parents[1])
    assert os.path.isdir(backend_dir)
    sys.modules.pop("prepare_socket_dir", None)

    standalone = importlib.import_module("prepare_socket_dir")

    assert standalone.RUN_DIR == psd.RUN_DIR
    assert standalone.USER_DIR_MODE == 0o700
    assert standalone.get_user_uid is not None
