import json
import os
import pwd
import subprocess
import tempfile
from pathlib import Path
import pytest
from unittest.mock import patch, MagicMock
from backend.service_manager import (
    get_binary_info,
    get_service_status,
    manage_service,
    resolve_username,
    get_service_unit_name,
    ensure_user_dir_permissions,
    install_code_server,
    CODE_SERVER_UPSTREAM_VERSION,
    read_pinned_version,
    get_or_create_user_token,
)
from backend.config_manager import UserResolutionError
from backend import service_manager
import stat


def test_get_binary_info_not_installed():
    with patch("shutil.which", return_value=None), \
         patch("os.path.isfile", return_value=False):
        info = get_binary_info()
        assert info["installed"] is False
        assert info["version"] is None
        assert info["path"] is None


def test_get_binary_info_candidate_fallback():
    with patch("shutil.which", return_value=None), \
         patch("os.path.isfile", side_effect=lambda p: p == "/usr/bin/code-server"), \
         patch("os.access", return_value=True):
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_proc.stdout = "4.139.1\n"
        with patch("subprocess.run", return_value=mock_proc):
            info = get_binary_info()
            assert info["installed"] is True
            assert info["path"] == "/usr/bin/code-server"
            assert info["version"] == "4.139.1"


def test_get_binary_info_version_failure():
    with patch("shutil.which", return_value="/usr/bin/code-server"), \
         patch("subprocess.run", side_effect=Exception("timeout")):
        info = get_binary_info()
        assert info["installed"] is True
        assert info["version"] == "Unknown"


def test_resolve_username_and_unit_name():
    assert resolve_username("alice") == "alice"
    assert get_service_unit_name("alice") == "code-server@alice.service"
    unit = get_service_unit_name("root")
    assert unit.startswith("code-server@") and unit.endswith(".service")


def test_get_service_status_success():
    mock_proc = MagicMock()
    mock_proc.returncode = 0
    mock_proc.stdout = "ActiveState=active\nUnitFileState=enabled\nMainPID=1234\nExecMainStartTimestamp=Sun 2026-09-27 10:00:00 UTC\n"
    with patch("subprocess.run", return_value=mock_proc):
        status = get_service_status("test-user")
        assert status["active"] is True
        assert status["state"] == "active"
        assert status["enabled"] is True
        assert status["pid"] == 1234
        assert status["started_at"] is not None


def test_get_service_status_error_handling():
    with patch("subprocess.run", side_effect=Exception("systemctl failure")):
        status = get_service_status("test-user")
        assert status["active"] is False
        assert status["state"] == "inactive"


def test_manage_service_valid_action():
    mock_proc = MagicMock()
    mock_proc.returncode = 0
    mock_proc.stdout = ""
    mock_proc.stderr = ""
    with patch("subprocess.run", return_value=mock_proc):
        res = manage_service("restart", "test-user")
        assert res["success"] is True


def test_manage_service_failure():
    mock_proc = MagicMock()
    mock_proc.returncode = 1
    mock_proc.stderr = "Unit not found."
    with patch("subprocess.run", return_value=mock_proc):
        res = manage_service("start", "test-user")
        assert res["success"] is False
        assert "Unit not found" in res["error"]


def test_manage_service_invalid_action():
    res = manage_service("invalid_action", "test-user")
    assert res["success"] is False
    assert "Invalid action" in res["error"]


def test_ensure_user_dir_permissions():
    ensure_user_dir_permissions("root")
    ensure_user_dir_permissions("nonexistent_user_xyz")


def test_ensure_user_dir_permissions_success():
    import pwd
    import tempfile
    with tempfile.TemporaryDirectory() as tmpdir:
        fake_home = os.path.join(tmpdir, "home", "testuser")
        cfg_dir = os.path.join(fake_home, ".config", "code-server")
        data_dir = os.path.join(fake_home, ".local", "share", "code-server", "extensions")
        os.makedirs(cfg_dir, exist_ok=True)
        os.makedirs(data_dir, exist_ok=True)
        with open(os.path.join(cfg_dir, "config.yaml"), "w") as f:
            f.write("bind-addr: 127.0.0.1:8080\n")
        with open(os.path.join(data_dir, "ext.json"), "w") as f:
            f.write("{}\n")

        fake_pw = pwd.struct_passwd(("testuser", "x", 1000, 1000, "Test User", fake_home, "/bin/bash"))
        with patch("pwd.getpwnam", return_value=fake_pw), \
             patch("os.chown") as mock_chown, \
             patch("os.chmod") as mock_chmod:
            ensure_user_dir_permissions("testuser")
            assert mock_chown.called
            assert mock_chmod.called

            with open(os.path.join(cfg_dir, "config.yaml"), "r") as f:
                content = f.read()
                assert "auth: none" in content
                assert "socket: /run/code-server/1000/code-server.sock" in content


def test_ensure_user_dir_new_cfg():
    import pwd
    import tempfile
    with tempfile.TemporaryDirectory() as tmpdir:
        fake_home = os.path.join(tmpdir, "home", "testuser")
        fake_pw = pwd.struct_passwd(("testuser", "x", 1000, 1000, "Test User", fake_home, "/bin/bash"))
        with patch("pwd.getpwnam", return_value=fake_pw), \
             patch("os.chown"), patch("os.chmod"):
            ensure_user_dir_permissions("testuser")
            cfg_file = os.path.join(fake_home, ".config", "code-server", "config.yaml")
            assert os.path.isfile(cfg_file)
            with open(cfg_file, "r") as f:
                content = f.read()
                assert "auth: none" in content


def test_ensure_user_dir_migrate():
    import pwd
    import tempfile
    with tempfile.TemporaryDirectory() as tmpdir:
        fake_home = os.path.join(tmpdir, "home", "testuser")
        cfg_dir = os.path.join(fake_home, ".config", "code-server")
        os.makedirs(cfg_dir, exist_ok=True)
        cfg_file = os.path.join(cfg_dir, "config.yaml")
        with open(cfg_file, "w") as f:
            f.write("socket: /run/code-server/1000/code-server.sock\nauth: none\n")

        fake_pw = pwd.struct_passwd(("testuser", "x", 1000, 1000, "Test User", fake_home, "/bin/bash"))
        with patch("pwd.getpwnam", return_value=fake_pw), \
             patch("os.chown"), patch("os.chmod"):
            ensure_user_dir_permissions("testuser")
            with open(cfg_file, "r") as f:
                content = f.read()
                assert "auth: none" in content


def test_ensure_dir_auth_none():
    import pwd
    import tempfile
    with tempfile.TemporaryDirectory() as tmpdir:
        fake_home = os.path.join(tmpdir, "home", "testuser")
        cfg_dir = os.path.join(fake_home, ".config", "code-server")
        os.makedirs(cfg_dir, exist_ok=True)
        cfg_file = os.path.join(cfg_dir, "config.yaml")
        with open(cfg_file, "w") as f:
            f.write("socket: /run/code-server/1000/code-server.sock\nauth: password\npassword: keep-this-secret\n")

        fake_pw = pwd.struct_passwd(("testuser", "x", 1000, 1000, "Test User", fake_home, "/bin/bash"))
        with patch("pwd.getpwnam", return_value=fake_pw), \
             patch("os.chown"), patch("os.chmod"):
            ensure_user_dir_permissions("testuser")
            with open(cfg_file, "r") as f:
                content = f.read()
                assert "auth: none" in content


def test_install_code_server_deb_success():
    with patch("shutil.which", side_effect=lambda x: "/usr/bin/apt-get" if x == "apt-get" else None), \
         patch("subprocess.run") as mock_run:
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_run.return_value = mock_proc

        res = install_code_server(CODE_SERVER_UPSTREAM_VERSION, "test-user")
        assert res["success"] is True
        assert CODE_SERVER_UPSTREAM_VERSION in res["output"]


def test_install_code_server_rpm_success():
    with patch("shutil.which", side_effect=lambda x: "/usr/bin/dnf" if x == "dnf" else None), \
         patch("subprocess.run") as mock_run:
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_run.return_value = mock_proc

        res = install_code_server(CODE_SERVER_UPSTREAM_VERSION, "test-user")
        assert res["success"] is True
        assert CODE_SERVER_UPSTREAM_VERSION in res["output"]


def test_install_code_server_no_pkg_manager():
    with patch("shutil.which", return_value=None):
        res = install_code_server(CODE_SERVER_UPSTREAM_VERSION, "test-user")
        assert res["success"] is False
        assert "No supported package manager" in res["error"]


def test_install_code_server_failure():
    with patch("shutil.which", side_effect=lambda x: "/usr/bin/apt-get" if x == "apt-get" else None), \
         patch("subprocess.run") as mock_run:
        mock_proc = MagicMock()
        mock_proc.returncode = 100
        mock_proc.stderr = "apt-get error"
        mock_run.return_value = mock_proc

        res = install_code_server(CODE_SERVER_UPSTREAM_VERSION, "test-user")
        assert res["success"] is False
        assert "apt-get error" in res["error"]


def test_manage_service_start_unlinks_socket():
    fake_pw = pwd.struct_passwd(("testuser", "x", 1000, 1000, "Test User", "/home/testuser", "/bin/bash"))
    mock_proc = MagicMock()
    mock_proc.returncode = 0
    with patch("pwd.getpwnam", return_value=fake_pw), \
         patch("backend.service_manager.resolve_username", return_value="testuser"), \
         patch("backend.service_manager.ensure_user_dir_permissions"), \
         patch("subprocess.run", return_value=mock_proc), \
         patch("os.path.exists", return_value=True), \
         patch("os.unlink") as mock_unlink:
        res = manage_service("start", "testuser")
        assert res["success"] is True
        assert mock_unlink.called


def test_ensure_user_dir_permissions_walk():
    with tempfile.TemporaryDirectory() as tmpdir:
        home = os.path.join(tmpdir, "home", "testuser")
        sub = os.path.join(home, "sub")
        os.makedirs(sub, exist_ok=True)
        file1 = os.path.join(sub, "f.txt")
        with open(file1, "w") as f:
            f.write("content")

        fake_pw = pwd.struct_passwd(("testuser", "x", 1000, 1000, "Test User", home, "/bin/bash"))
        with patch("pwd.getpwnam", return_value=fake_pw), \
             patch("backend.service_manager.resolve_username", return_value="testuser"), \
             patch("os.chown") as mock_chown, \
             patch("os.chmod") as mock_chmod:
            ensure_user_dir_permissions("testuser")
            assert mock_chown.called
            assert mock_chmod.called


def test_manage_service_invalid_action():
    res = manage_service("invalid_action", "testuser")
    assert res["success"] is False
    assert "Invalid action" in res["error"]


def test_read_pinned_version():
    # Version literals are intentionally absent: the expected values are read
    # from upstream.json at test time. The automated upstream-sync PRs only
    # rewrite that file, so hardcoding a pin here would fail CI on every bump.
    # This test pins the parser contract (echo the configured pin verbatim),
    # not the current pin values, which upstream.json owns.
    fallback = "0.0.0"
    upstream_json = Path(__file__).resolve().parents[2] / "upstream.json"
    packages = json.loads(upstream_json.read_text(encoding="utf-8"))["packages"]
    expected = {pkg["name"]: pkg["version"] for pkg in packages}

    # service_manager resolves these package names at import time; if the
    # manifest ever dropped one, the loop below would silently stop covering it.
    assert {"code-server", "caddy"} <= set(expected)

    for name, version in expected.items():
        assert version != fallback
        assert read_pinned_version(name, fallback=fallback) == version

    # Unknown package names must still yield the caller-supplied fallback.
    assert read_pinned_version("not-a-real-package", fallback=fallback) == fallback


def test_user_sock_dir_perms(tmp_path):
    """Runtime dirs: 0755 root:root parent, 0700 user dir (real filesystem)."""
    base = tmp_path / "run-code-server"
    home = tmp_path / "home"
    home.mkdir()
    fake_pw = pwd.struct_passwd(("alice", "x", 1001, 1001, "Alice", str(home), "/bin/bash"))

    with patch("pwd.getpwnam", return_value=fake_pw), \
         patch("backend.service_manager.resolve_username", return_value="alice"), \
         patch.object(service_manager, "RUN_CODE_SERVER_BASE_DIR", str(base)), \
         patch("os.fchown") as mock_fchown, \
         patch("os.fchmod") as mock_fchmod:
        ensure_user_dir_permissions("alice")

    user_dir = base / "1001"
    assert stat.S_IMODE(base.stat().st_mode) == 0o755
    assert stat.S_IMODE(user_dir.stat().st_mode) == 0o700
    assert [c.args[1] for c in mock_fchmod.call_args_list] == [0o755, 0o700]
    assert [c.args[1:] for c in mock_fchown.call_args_list] == [(0, 0), (1001, 1001)]


def test_get_or_create_token(tmp_path):
    fake_pw = pwd.struct_passwd(("alice", "x", 1001, 1002, "Alice", "/home/alice", "/bin/bash"))
    chown_calls = []
    fchown_calls = []

    def mock_chown(path, uid, gid):
        chown_calls.append((str(path), uid, gid))

    def mock_fchown(fd, uid, gid):
        fchown_calls.append((uid, gid))

    base_dir = tmp_path / "run_code_server"
    with patch("pwd.getpwnam", return_value=fake_pw), \
         patch("backend.service_manager.resolve_username", return_value="alice"), \
         patch("backend.service_manager.get_user_uid", return_value=1001), \
         patch("backend.service_manager.RUN_CODE_SERVER_BASE_DIR", str(base_dir)), \
         patch("os.chown", side_effect=mock_chown), \
         patch("os.fchown", side_effect=mock_fchown):

        token1 = get_or_create_user_token("alice")
        assert token1 and len(token1) >= 32

        user_dir = base_dir / "1001"
        tokens_dir = user_dir / "tokens"
        token_file = user_dir / "token"
        token_sym_file = tokens_dir / token1

        # Check directory mode (0700)
        assert oct(tokens_dir.stat().st_mode & 0o777) == "0o700"

        # Check token file mode (0600) and content
        assert oct(token_file.stat().st_mode & 0o777) == "0o600"
        assert token_file.read_text().strip() == token1

        # Check tokens/<token> file mode (0600)
        assert oct(token_sym_file.stat().st_mode & 0o777) == "0o600"

        # Directory ownership is applied to the descriptor (never through a
        # path): parent 0:0, then the user dir and the tokens dir as 1001:1002.
        assert fchown_calls == [(0, 0), (1001, 1002), (1001, 1002)]
        # Verify file chown calls targeted 1001:1002
        assert (str(token_file), 1001, 1002) in chown_calls
        assert (str(token_sym_file), 1001, 1002) in chown_calls

        # Call again: token stability
        token2 = get_or_create_user_token("alice")
        assert token2 == token1

        # Delete file in tokens dir, verify recreated on next call
        token_sym_file.unlink()
        assert not token_sym_file.exists()

        token3 = get_or_create_user_token("alice")
        assert token3 == token1
        assert token_sym_file.exists()


def test_invalidate_user_token(tmp_path):
    from backend.service_manager import invalidate_user_token

    base_dir = tmp_path / "run_code_server"
    user_dir = base_dir / "1001"
    tokens_dir = user_dir / "tokens"
    tokens_dir.mkdir(parents=True)
    token_file = user_dir / "token"
    token_file.write_text("token-abc")
    (tokens_dir / "token-abc").write_text("token-abc")
    (tokens_dir / "token-old").write_text("token-old")

    with patch("backend.service_manager.get_user_uid", return_value=1001), \
         patch("backend.service_manager.RUN_CODE_SERVER_BASE_DIR", str(base_dir)):
        result = invalidate_user_token("alice")
        assert result is True
        assert not token_file.exists()
        assert not (tokens_dir / "token-abc").exists()
        assert not (tokens_dir / "token-old").exists()


def test_has_active_cockpit_sessions():
    from backend.service_manager import has_active_cockpit_sessions

    # Case 1: active session exists
    list_proc = MagicMock(returncode=0, stdout="  2  1001 alice seat0\n  3  1002 bob   seat0\n")
    show_proc = MagicMock(returncode=0, stdout="Id=2\nUser=1001\nName=alice\nService=cockpit\nState=active\n")

    def run_side_effect(cmd, *args, **kwargs):
        if "list-sessions" in cmd:
            return list_proc
        if "show-session" in cmd:
            return show_proc
        return MagicMock(returncode=1)

    with patch("subprocess.run", side_effect=run_side_effect):
        assert has_active_cockpit_sessions("alice") is True

    # Case 2: session exists but not cockpit service
    show_proc_ssh = MagicMock(returncode=0, stdout="Id=2\nUser=1001\nName=alice\nService=sshd\nState=active\n")
    with patch("subprocess.run", side_effect=lambda cmd, *a, **kw: list_proc if "list-sessions" in cmd else show_proc_ssh):
        assert has_active_cockpit_sessions("alice") is False

    # Case 3: session is closing / inactive
    show_proc_inactive = MagicMock(returncode=0, stdout="Id=2\nUser=1001\nName=alice\nService=cockpit\nState=closing\n")
    with patch("subprocess.run", side_effect=lambda cmd, *a, **kw: list_proc if "list-sessions" in cmd else show_proc_inactive):
        assert has_active_cockpit_sessions("alice") is False

    # Case 4: loginctl command not found / error
    with patch("subprocess.run", side_effect=FileNotFoundError):
        assert has_active_cockpit_sessions("alice") is False


def test_cleanup_user_session_with_live_clients_touches_nothing():
    from backend.service_manager import cleanup_user_session

    with patch("backend.service_manager.code_server_has_live_clients", return_value=True) as mock_live, \
         patch("backend.service_manager.has_active_cockpit_sessions") as mock_active, \
         patch("backend.service_manager.invalidate_user_token") as mock_inval, \
         patch("backend.service_manager.manage_service") as mock_manage, \
         patch("backend.service_manager.is_code_server_unit_active") as mock_unit_active:
        res = cleanup_user_session("alice")

    assert res["cleaned"] is False
    assert res["reason"] == "active_clients_exist"
    mock_live.assert_called_once_with("alice")
    # A live workbench means: no logind probe, no stop, no token deletion
    mock_active.assert_not_called()
    mock_manage.assert_not_called()
    mock_unit_active.assert_not_called()
    mock_inval.assert_not_called()


def test_cleanup_user_session_with_active_cockpit_sessions():
    from backend.service_manager import cleanup_user_session

    with patch("backend.service_manager.code_server_has_live_clients", return_value=False) as mock_live, \
         patch("backend.service_manager.has_active_cockpit_sessions", return_value=True) as mock_active, \
         patch("backend.service_manager.invalidate_user_token") as mock_inval, \
         patch("backend.service_manager.manage_service") as mock_manage:
        res = cleanup_user_session("alice")

    assert res == {"cleaned": False, "reason": "active_sessions_exist"}
    mock_live.assert_called_once_with("alice")
    mock_active.assert_called_once_with("alice")
    mock_inval.assert_not_called()
    mock_manage.assert_not_called()


def test_cleanup_user_session_no_clients_no_sessions_stops_then_deletes():
    from backend.service_manager import cleanup_user_session

    order = []

    def fake_manage(action, user=None):
        order.append(("manage", action, user))
        return {"success": True, "error": None}

    def fake_invalidate(user=None):
        order.append(("invalidate", user))
        return True

    with patch("backend.service_manager.code_server_has_live_clients", return_value=False), \
         patch("backend.service_manager.has_active_cockpit_sessions", return_value=False), \
         patch("backend.service_manager.manage_service", side_effect=fake_manage), \
         patch("backend.service_manager.is_code_server_unit_active", return_value=False), \
         patch("backend.service_manager.invalidate_user_token", side_effect=fake_invalidate):
        res = cleanup_user_session("alice")

    assert res == {"cleaned": True, "token_invalidated": True, "service_stopped": True}
    # The unit is stopped first; the token is only released once it is verified inactive
    assert order == [("manage", "stop", "alice"), ("invalidate", "alice")]


def test_cleanup_user_session_stop_failure_keeps_token():
    from backend.service_manager import cleanup_user_session

    failed = {"success": False, "error": "Job for code-server@alice.service failed"}
    with patch("backend.service_manager.code_server_has_live_clients", return_value=False), \
         patch("backend.service_manager.has_active_cockpit_sessions", return_value=False), \
         patch("backend.service_manager.manage_service", return_value=failed), \
         patch("backend.service_manager.is_code_server_unit_active", return_value=False), \
         patch("backend.service_manager.invalidate_user_token") as mock_inval:
        res = cleanup_user_session("alice")

    assert res["cleaned"] is False
    assert res["reason"] == "service_stop_failed"
    assert res["error"] == "Job for code-server@alice.service failed"
    assert res["token_invalidated"] is False
    mock_inval.assert_not_called()


def test_cleanup_user_session_unit_still_active_keeps_token():
    from backend.service_manager import cleanup_user_session

    with patch("backend.service_manager.code_server_has_live_clients", return_value=False), \
         patch("backend.service_manager.has_active_cockpit_sessions", return_value=False), \
         patch("backend.service_manager.manage_service", return_value={"success": True}), \
         patch("backend.service_manager.is_code_server_unit_active", return_value=True), \
         patch("backend.service_manager.invalidate_user_token") as mock_inval:
        res = cleanup_user_session("alice")

    assert res["cleaned"] is False
    assert res["reason"] == "service_still_active"
    assert res["token_invalidated"] is False
    mock_inval.assert_not_called()


def test_cleanup_user_session_exception_keeps_token():
    from backend.service_manager import cleanup_user_session

    with patch("backend.service_manager.code_server_has_live_clients",
               side_effect=RuntimeError("unexpected")), \
         patch("backend.service_manager.invalidate_user_token") as mock_inval, \
         patch("backend.service_manager.manage_service") as mock_manage:
        res = cleanup_user_session("alice")

    assert res["cleaned"] is False
    assert res["reason"] == "cleanup_error"
    assert "unexpected" in res["error"]
    assert res["token_invalidated"] is False
    mock_inval.assert_not_called()
    mock_manage.assert_not_called()


def test_is_code_server_unit_active():
    from backend.service_manager import is_code_server_unit_active

    with patch("subprocess.run", return_value=MagicMock(returncode=0, stdout="active\n")):
        assert is_code_server_unit_active("alice") is True

    with patch("subprocess.run", return_value=MagicMock(returncode=3, stdout="inactive\n")):
        assert is_code_server_unit_active("alice") is False

    with patch("subprocess.run", return_value=MagicMock(returncode=3, stdout="failed\n")):
        assert is_code_server_unit_active("alice") is False

    # systemd 257 prints active/reloading/inactive/failed/activating/deactivating/
    # maintenance/refreshing. Anything unrecognised (e.g. "unknown") -> assume active
    with patch("subprocess.run", return_value=MagicMock(returncode=4, stdout="unknown\n")):
        assert is_code_server_unit_active("alice") is True

    with patch("subprocess.run", return_value=MagicMock(returncode=0, stdout="")):
        assert is_code_server_unit_active("alice") is True

    with patch("subprocess.run", side_effect=FileNotFoundError("systemctl")):
        assert is_code_server_unit_active("alice") is True


def test_invalidate_user_token_edge_cases(tmp_path):
    from backend.service_manager import invalidate_user_token

    base_dir = tmp_path / "run_code_server"
    user_dir = base_dir / "1001"
    # Neither token file nor tokens dir exist
    with patch("backend.service_manager.get_user_uid", return_value=1001), \
         patch("backend.service_manager.RUN_CODE_SERVER_BASE_DIR", str(base_dir)):
        assert invalidate_user_token("alice") is True

    # Tokens dir exists with subdirectories and unremovable files
    tokens_dir = user_dir / "tokens"
    tokens_dir.mkdir(parents=True)
    token_file = user_dir / "token"
    token_file.write_text("token-test")
    (tokens_dir / "subdir").mkdir()

    with patch("backend.service_manager.get_user_uid", return_value=1001), \
         patch("backend.service_manager.RUN_CODE_SERVER_BASE_DIR", str(base_dir)), \
         patch("os.unlink", side_effect=OSError("unlink error")):
        assert invalidate_user_token("alice") is True


def test_has_active_cockpit_sessions_edge_cases():
    from backend.service_manager import has_active_cockpit_sessions

    # Empty stdout
    proc_empty = MagicMock(returncode=0, stdout="   \n")
    with patch("subprocess.run", return_value=proc_empty):
        assert has_active_cockpit_sessions("alice") is False

    # Returncode != 0
    proc_err = MagicMock(returncode=1, stdout="error")
    with patch("subprocess.run", return_value=proc_err):
        assert has_active_cockpit_sessions("alice") is False

    # Short line and non-matching user
    proc_list = MagicMock(returncode=0, stdout="short\n  2  1002 bob seat0\n  3  1001 alice seat0\n")
    # show-session failure for alice
    proc_show_err = MagicMock(returncode=1, stdout="")
    with patch("subprocess.run", side_effect=[proc_list, proc_show_err]):
        assert has_active_cockpit_sessions("alice") is False

    # show-session with lines without '=' or exception
    proc_list2 = MagicMock(returncode=0, stdout="  3  1001 alice seat0\n")
    proc_show_no_eq = MagicMock(returncode=0, stdout="NO_EQUAL_LINE\nService=cockpit\nState=active\n")
    with patch("subprocess.run", side_effect=[proc_list2, proc_show_no_eq]):
        assert has_active_cockpit_sessions("alice") is True





# --- /proc/net/unix layout on Linux v6.12 (St values from include/net/sock.h):
# 01 = SS_UNCONNECTED (listener and bound/idle sockets), 02 = SS_CONNECTING,
# 03 = SS_CONNECTED, 04 = SS_DISCONNECTING. A connected pair shows RefCount 3 on both
# endpoints; the accepted server-side socket keeps the bound path, while the client
# endpoint is pathless. Shape captured on a Debian 13 host with a VS Code workbench open.
PROC_NET_UNIX_SAMPLE = """Num       RefCount Protocol Flags    Type St Inode Path
0000000000000000: 00000002 00000000 00010000 0001 01 25030 /run/code-server/1000/code-server.sock
0000000000000000: 00000003 00000000 00000000 0001 03 25031 /run/code-server/1000/code-server.sock
0000000000000000: 00000003 00000000 00000000 0001 03 25032
0000000000000000: 00000002 00000000 00010000 0001 01 25033 /run/code-server/1000.sock
0000000000000000: 00000003 00000000 00000000 0001 03 25034 /run/code-server/1000.sock
0000000000000000: 00000002 00000000 00010000 0001 01 25035 /run/code-server/1001/code-server.sock
0000000000000000: 00000003 00000000 00000000 0001 03 25036 /run/code-server/1001/code-server.sock
0000000000000000: 00000004 00000000 00000000 0001 04 25037 /run/code-server/1000/code-server.sock
0000000000000000: 00000002 00000000 00010000 0001 01 25038 @/tmp/.X11-unix/X0
"""

CONNECTED_SOCK = "/run/code-server/1000/code-server.sock"


def _proc_table(lines):
    return "Num       RefCount Protocol Flags    Type St Inode Path\n" + "\n".join(lines) + "\n"


def test_count_unix_socket_clients_counts_only_connected_sockets():
    from backend.service_manager import count_unix_socket_clients

    # listener (01) ignored; connected (03) and disconnecting (04) counted;
    # the pathless client endpoint is ignored
    assert count_unix_socket_clients(PROC_NET_UNIX_SAMPLE, [CONNECTED_SOCK]) == 2
    assert count_unix_socket_clients(PROC_NET_UNIX_SAMPLE, ["/run/code-server/1000.sock"]) == 1
    # uid 1001 entry is a different user's socket
    assert count_unix_socket_clients(
        PROC_NET_UNIX_SAMPLE, ["/run/code-server/1001/code-server.sock"]
    ) == 1


def test_count_unix_socket_clients_listener_only_is_zero():
    from backend.service_manager import count_unix_socket_clients

    listener_only = "\n".join(
        line
        for line in PROC_NET_UNIX_SAMPLE.splitlines()
        if line.startswith("Num") or line.split()[5:6] == ["01"]
    )
    assert count_unix_socket_clients(listener_only, [CONNECTED_SOCK]) == 0
    # No candidate paths -> nothing to match
    assert count_unix_socket_clients(PROC_NET_UNIX_SAMPLE, []) == 0


def test_get_code_server_socket_paths_includes_uid_and_name_variants(tmp_path):
    from backend.service_manager import get_code_server_socket_paths

    with patch("backend.service_manager.resolve_username", return_value="alice"), \
         patch("backend.service_manager.get_user_uid", return_value=1234), \
         patch("backend.service_manager.get_default_socket_path_for_user",
               return_value="/run/code-server/1234/code-server.sock"), \
         patch("backend.service_manager.get_user_config_path",
               return_value=str(tmp_path / "missing.yaml")):
        paths = get_code_server_socket_paths("alice")

    assert "/run/code-server/1234/code-server.sock" in paths
    assert "/run/code-server/alice/code-server.sock" in paths
    assert len(paths) == len(set(paths))


def test_get_code_server_socket_paths_includes_flat_legacy_socket(tmp_path):
    from backend.service_manager import get_code_server_socket_paths

    with patch("backend.service_manager.resolve_username", return_value="alice"), \
         patch("backend.service_manager.get_user_uid", return_value=1000), \
         patch("backend.service_manager.get_default_socket_path_for_user",
               return_value="/run/code-server/1000/code-server.sock"), \
         patch("backend.service_manager.get_user_config_path",
               return_value=str(tmp_path / "missing.yaml")):
        paths = get_code_server_socket_paths("alice")

    # packaging/caddy/Caddyfile proxies to BOTH the nested and the flat (pre-#90) socket
    assert "/run/code-server/1000/code-server.sock" in paths
    assert "/run/code-server/1000.sock" in paths


def test_get_code_server_socket_paths_includes_configured_socket(tmp_path):
    from backend.service_manager import get_code_server_socket_paths

    custom_sock = "/run/code-server/custom/cs.sock"
    cfg = tmp_path / "config.yaml"
    cfg.write_text("socket: %s\nsocket-mode: 0660\nauth: none\n" % custom_sock)

    with patch("backend.service_manager.resolve_username", return_value="alice"), \
         patch("backend.service_manager.get_user_uid", return_value=1000), \
         patch("backend.service_manager.get_default_socket_path_for_user",
               return_value="/run/code-server/1000/code-server.sock"), \
         patch("backend.service_manager.get_user_config_path", return_value=str(cfg)):
        paths = get_code_server_socket_paths("alice")

    assert custom_sock in paths


def test_get_code_server_socket_paths_root_and_error_fallbacks(tmp_path):
    from backend.service_manager import get_code_server_socket_paths

    with patch("backend.service_manager.resolve_username", return_value="root"), \
         patch("backend.service_manager.get_user_config_path",
               return_value=str(tmp_path / "missing.yaml")):
        paths = get_code_server_socket_paths("root")

    assert "/run/code-server/0/code-server.sock" in paths
    assert "/run/code-server/0.sock" in paths
    # get_user_uid() falls back to 1000 for root: that must not leak into root's set
    assert "/run/code-server/1000.sock" not in paths

    # Resolution failures must not raise; uid/name variants are simply skipped
    with patch("backend.service_manager.resolve_username", side_effect=RuntimeError("no passwd")), \
         patch("backend.service_manager.get_default_socket_path_for_user",
               side_effect=RuntimeError("boom")), \
         patch("backend.service_manager.get_user_uid", side_effect=RuntimeError("boom")), \
         patch("backend.service_manager.get_user_config_path",
               side_effect=RuntimeError("boom")), \
         patch("backend.service_manager.parse_code_server_config",
               side_effect=RuntimeError("boom")):
        assert get_code_server_socket_paths("ghost") == []


def test_get_code_server_socket_paths_skips_unreadable_config(tmp_path):
    from backend.service_manager import get_code_server_socket_paths

    with patch("backend.service_manager.resolve_username", return_value="alice"), \
         patch("backend.service_manager.get_user_uid", return_value=1000), \
         patch("backend.service_manager.get_default_socket_path_for_user",
               return_value="/run/code-server/1000/code-server.sock"), \
         patch("backend.service_manager.get_user_config_path",
               return_value=str(tmp_path / "config.yaml")), \
         patch("backend.service_manager.parse_code_server_config",
               side_effect=RuntimeError("unparsable")):
        paths = get_code_server_socket_paths("alice")

    assert paths[0] == "/run/code-server/1000/code-server.sock"
    assert "/run/code-server/1000.sock" in paths


def test_code_server_has_live_clients_detects_connected_client(tmp_path):
    from backend.service_manager import code_server_has_live_clients

    proc_file = tmp_path / "unix"
    proc_file.write_text(PROC_NET_UNIX_SAMPLE)
    with patch("backend.service_manager.get_code_server_socket_paths", return_value=[CONNECTED_SOCK]), \
         patch("backend.service_manager.PROC_NET_UNIX_PATH", str(proc_file)):
        assert code_server_has_live_clients("alice") is True


def test_code_server_has_live_clients_detects_client_on_flat_legacy_socket(tmp_path):
    from backend.service_manager import code_server_has_live_clients

    flat_sock = "/run/code-server/1000.sock"
    proc_file = tmp_path / "unix"
    proc_file.write_text(
        _proc_table(
            [
                "0000000000000000: 00000002 00000000 00010000 0001 01 25033 " + flat_sock,
                "0000000000000000: 00000003 00000000 00000000 0001 03 25034 " + flat_sock,
            ]
        )
    )

    with patch("backend.service_manager.resolve_username", return_value="alice"), \
         patch("backend.service_manager.get_user_uid", return_value=1000), \
         patch("backend.service_manager.get_default_socket_path_for_user",
               return_value="/run/code-server/1000/code-server.sock"), \
         patch("backend.service_manager.get_user_config_path",
               return_value=str(tmp_path / "missing.yaml")), \
         patch("backend.service_manager.PROC_NET_UNIX_PATH", str(proc_file)):
        assert code_server_has_live_clients("alice") is True


def test_code_server_has_live_clients_detects_client_on_configured_socket(tmp_path):
    from backend.service_manager import code_server_has_live_clients

    custom_sock = "/run/code-server/custom/cs.sock"
    cfg = tmp_path / "config.yaml"
    cfg.write_text("socket: %s\nsocket-mode: 0660\nauth: none\n" % custom_sock)
    proc_file = tmp_path / "unix"
    proc_file.write_text(
        _proc_table(
            [
                "0000000000000000: 00000002 00000000 00010000 0001 01 26001 " + custom_sock,
                "0000000000000000: 00000003 00000000 00000000 0001 03 26002 " + custom_sock,
            ]
        )
    )

    with patch("backend.service_manager.resolve_username", return_value="alice"), \
         patch("backend.service_manager.get_user_uid", return_value=1000), \
         patch("backend.service_manager.get_default_socket_path_for_user",
               return_value="/run/code-server/1000/code-server.sock"), \
         patch("backend.service_manager.get_user_config_path", return_value=str(cfg)), \
         patch("backend.service_manager.PROC_NET_UNIX_PATH", str(proc_file)):
        assert code_server_has_live_clients("alice") is True


def test_code_server_has_live_clients_false_when_only_listener_is_bound(tmp_path):
    from backend.service_manager import code_server_has_live_clients

    listener_only = "\n".join(
        line
        for line in PROC_NET_UNIX_SAMPLE.splitlines()
        if line.startswith("Num") or line.split()[5:6] == ["01"]
    )
    proc_file = tmp_path / "unix"
    proc_file.write_text(listener_only)
    with patch("backend.service_manager.get_code_server_socket_paths", return_value=[CONNECTED_SOCK]), \
         patch("backend.service_manager.PROC_NET_UNIX_PATH", str(proc_file)):
        assert code_server_has_live_clients("alice") is False


def test_code_server_has_live_clients_fail_safe_when_proc_unavailable():
    from backend.service_manager import code_server_has_live_clients

    with patch("backend.service_manager.get_code_server_socket_paths", return_value=[CONNECTED_SOCK]), \
         patch("backend.service_manager._read_proc_net_unix",
               side_effect=FileNotFoundError("/proc/net/unix")):
        assert code_server_has_live_clients("alice") is True


def test_read_proc_net_unix_reads_from_path(tmp_path):
    from backend.service_manager import _read_proc_net_unix

    proc_file = tmp_path / "unix"
    proc_file.write_text(PROC_NET_UNIX_SAMPLE)
    assert CONNECTED_SOCK in _read_proc_net_unix(str(proc_file))


def test_read_proc_net_unix_rejects_truncated_table(tmp_path):
    from backend.service_manager import PROC_NET_UNIX_MAX_BYTES, _read_proc_net_unix

    oversized = tmp_path / "unix-oversized"
    oversized.write_bytes(b"x" * (PROC_NET_UNIX_MAX_BYTES + 1))
    with pytest.raises(ValueError):
        _read_proc_net_unix(str(oversized))

    exact = tmp_path / "unix-exact"
    exact.write_bytes(b"x" * PROC_NET_UNIX_MAX_BYTES)
    assert len(_read_proc_net_unix(str(exact))) == PROC_NET_UNIX_MAX_BYTES


def test_code_server_has_live_clients_true_when_table_exceeds_read_cap(tmp_path):
    """Regression (#158 review): a capped read hides the client row and fails OPEN.

    Kernel socket rows are emitted in hash-bucket order, so on a large table the
    connected client endpoint can sit beyond any fixed read cap. A truncated table
    must be treated as "clients may be connected", never as "no clients".
    """
    from backend.service_manager import PROC_NET_UNIX_MAX_BYTES, code_server_has_live_clients

    lines = []
    written = 0
    index = 0
    while written <= PROC_NET_UNIX_MAX_BYTES + 4096:
        line = (
            "0000000000000000: 00000002 00000000 00010000 0001 01 %06d "
            "/run/unrelated/socket-%06d.sock" % (index, index)
        )
        lines.append(line)
        written += len(line) + 1
        index += 1

    lines.append(
        "0000000000000000: 00000003 00000000 00000000 0001 03 900001 " + CONNECTED_SOCK
    )
    table = _proc_table(lines)
    assert len(table) > PROC_NET_UNIX_MAX_BYTES
    assert table.index(CONNECTED_SOCK) > PROC_NET_UNIX_MAX_BYTES

    proc_file = tmp_path / "unix"
    proc_file.write_text(table)

    with patch("backend.service_manager.get_code_server_socket_paths", return_value=[CONNECTED_SOCK]), \
         patch("backend.service_manager.PROC_NET_UNIX_PATH", str(proc_file)):
        assert code_server_has_live_clients("alice") is True


def test_install_code_server_resolves_user_before_any_package_manager_work():
    """Fail closed: an unresolvable caller must not reach apt/dnf or systemctl."""
    with patch("shutil.which", return_value="/usr/bin/apt-get") as mock_which, \
         patch("subprocess.run") as mock_run, \
         patch("backend.service_manager.manage_service") as mock_manage:
        with pytest.raises(UserResolutionError) as excinfo:
            install_code_server(CODE_SERVER_UPSTREAM_VERSION, "ghost-account-159")

        assert "--user" in str(excinfo.value)
        mock_which.assert_not_called()
        mock_run.assert_not_called()
        mock_manage.assert_not_called()


REBUILT_USER = "nils"
RESET_FAILED = "reset-failed"


def _recording_run(calls, reset_rc=0, start_rc=0, raise_on_reset=False):
    """subprocess.run stand-in that records every systemctl invocation."""

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        proc = MagicMock()
        proc.stdout = ""
        proc.stderr = ""
        if cmd[:2] == ["systemctl", RESET_FAILED]:
            if raise_on_reset:
                raise subprocess.SubprocessError("reset-failed exploded")
            proc.returncode = reset_rc
            proc.stderr = "unknown unit" if reset_rc else ""
            return proc
        proc.returncode = start_rc
        proc.stderr = "Job for code-server@nils.service failed." if start_rc else ""
        return proc

    return fake_run


def test_manage_service_resets_failed_before_start():
    """A rate-limited unit ("Start request repeated too quickly") must be retryable."""
    calls = []

    with patch("backend.service_manager.ensure_user_dir_permissions"), \
         patch("backend.service_manager.resolve_username", return_value=REBUILT_USER), \
         patch("pwd.getpwnam", side_effect=KeyError(REBUILT_USER)), \
         patch("subprocess.run", side_effect=_recording_run(calls)):
        res = manage_service("start", REBUILT_USER)

    assert res["success"] is True
    assert calls[0][:3] == ["systemctl", RESET_FAILED, f"code-server@{REBUILT_USER}.service"]
    assert calls[1][:3] == ["systemctl", "start", f"code-server@{REBUILT_USER}.service"]
    assert len(calls) == 2


def test_manage_service_resets_failed_before_restart():
    calls = []

    with patch("backend.service_manager.ensure_user_dir_permissions"), \
         patch("backend.service_manager.resolve_username", return_value=REBUILT_USER), \
         patch("pwd.getpwnam", side_effect=KeyError(REBUILT_USER)), \
         patch("subprocess.run", side_effect=_recording_run(calls)):
        res = manage_service("restart", REBUILT_USER)

    assert res["success"] is True
    assert calls[0][:2] == ["systemctl", RESET_FAILED]
    assert calls[1][:3] == ["systemctl", "restart", f"code-server@{REBUILT_USER}.service"]


@pytest.mark.parametrize("reset_rc,raise_on_reset", [(1, False), (0, True)])
def test_manage_service_reset_failed_failure_does_not_abort_start(reset_rc, raise_on_reset):
    """reset-failed is a best-effort no-op on healthy units: never block the start."""
    calls = []

    with patch("backend.service_manager.ensure_user_dir_permissions"), \
         patch("backend.service_manager.resolve_username", return_value=REBUILT_USER), \
         patch("pwd.getpwnam", side_effect=KeyError(REBUILT_USER)), \
         patch("subprocess.run",
               side_effect=_recording_run(calls, reset_rc=reset_rc, raise_on_reset=raise_on_reset)):
        res = manage_service("start", REBUILT_USER)

    assert res["success"] is True
    assert calls[1][:3] == ["systemctl", "start", f"code-server@{REBUILT_USER}.service"]


def test_manage_service_still_reports_start_failure_after_reset_failed():
    calls = []

    with patch("backend.service_manager.ensure_user_dir_permissions"), \
         patch("backend.service_manager.resolve_username", return_value=REBUILT_USER), \
         patch("pwd.getpwnam", side_effect=KeyError(REBUILT_USER)), \
         patch("subprocess.run", side_effect=_recording_run(calls, start_rc=1)):
        res = manage_service("start", REBUILT_USER)

    assert res["success"] is False
    assert "code-server@nils.service failed" in res["error"]


def test_manage_service_stop_does_not_reset_failed():
    calls = []

    with patch("backend.service_manager.ensure_user_dir_permissions"), \
         patch("pwd.getpwnam", side_effect=KeyError(REBUILT_USER)), \
         patch("subprocess.run", side_effect=_recording_run(calls)):
        res = manage_service("stop", REBUILT_USER)

    assert res["success"] is True
    assert calls == [["systemctl", "stop", f"code-server@{REBUILT_USER}.service"]]


# --- CWE-59: the root-side helper must never chmod/chown through a symlink ---

RUN_DIR_UID = 1000


def _pw(uid=RUN_DIR_UID, gid=RUN_DIR_UID, home="/home/testuser", name="testuser"):
    return pwd.struct_passwd((name, "x", uid, gid, "Test User", home, "/bin/bash"))


def test_ensure_user_dir_permissions_refuses_symlinked_user_run_dir(tmp_path):
    """'<uid> -> /etc' planted in the runtime dir must not be followed."""
    base = tmp_path / "run-code-server"
    base.mkdir()
    os.chmod(base, 0o755)
    target = tmp_path / "etc-like"
    target.mkdir()
    os.chmod(target, 0o755)
    home = tmp_path / "home"
    home.mkdir()
    link = base / str(RUN_DIR_UID)
    link.symlink_to(target, target_is_directory=True)

    with patch.object(service_manager, "RUN_CODE_SERVER_BASE_DIR", str(base)), \
         patch("pwd.getpwnam", return_value=_pw(home=str(home))), \
         patch("backend.service_manager.resolve_username", return_value="testuser"), \
         patch("os.fchown") as mock_fchown, \
         patch("os.fchmod") as mock_fchmod:
        ensure_user_dir_permissions("testuser")

    # Only the real, root-owned parent was (re)asserted: 0755 / 0:0.
    assert [c.args[1] for c in mock_fchmod.call_args_list] == [0o755]
    assert [c.args[1:] for c in mock_fchown.call_args_list] == [(0, 0)]
    # The victim directory kept its mode/owner and the symlink was not replaced.
    assert stat.S_IMODE(target.stat().st_mode) == 0o755
    assert link.is_symlink()


def test_get_or_create_user_token_refuses_symlinked_tokens_dir(tmp_path):
    """The token dir lives inside a user-owned 0700 dir, so it is user-controlled."""
    base = tmp_path / "run-code-server"
    user_dir = base / str(RUN_DIR_UID)
    user_dir.mkdir(parents=True)
    os.chmod(user_dir, 0o700)
    target = tmp_path / "etc-like"
    target.mkdir()
    os.chmod(target, 0o755)
    (user_dir / "tokens").symlink_to(target, target_is_directory=True)

    with patch.object(service_manager, "RUN_CODE_SERVER_BASE_DIR", str(base)), \
         patch("pwd.getpwnam", return_value=_pw()), \
         patch("backend.service_manager.resolve_username", return_value="testuser"), \
         patch("os.fchown") as mock_fchown, \
         patch("os.fchmod") as mock_fchmod:
        token = get_or_create_user_token("testuser")

    assert token
    # Parent (0755 root) and user dir (0700) only; the planted "tokens" link is never opened.
    assert [c.args[1] for c in mock_fchmod.call_args_list] == [0o755, 0o700]
    assert [c.args[1:] for c in mock_fchown.call_args_list] == [(0, 0), (RUN_DIR_UID, RUN_DIR_UID)]
    assert stat.S_IMODE(target.stat().st_mode) == 0o755
    # Nothing was written into (or through) the planted symlink.
    assert list(target.iterdir()) == []
    # The token file itself still lands next to it, in the real user dir.
    assert (user_dir / "token").is_file()


def test_home_walk_skips_planted_symlinks(tmp_path):
    """~/.config/code-server is user-writable: a symlink there must not be chowned."""
    home = tmp_path / "home"
    cfg = home / ".config" / "code-server"
    cfg.mkdir(parents=True)
    victim = tmp_path / "victim.txt"
    victim.write_text("root-owned")
    os.chmod(victim, 0o644)
    (cfg / "planted").symlink_to(victim)

    with patch.object(service_manager, "RUN_CODE_SERVER_BASE_DIR", str(tmp_path / "run")), \
         patch("pwd.getpwnam", return_value=_pw(home=str(home))), \
         patch("backend.service_manager.resolve_username", return_value="testuser"), \
         patch("os.fchown"), patch("os.fchmod"), \
         patch("os.chown") as mock_chown, \
         patch("os.chmod") as mock_chmod:
        ensure_user_dir_permissions("testuser")

    assert all(str(c.args[0]) != str(victim) for c in mock_chown.call_args_list)
    assert all(str(c.args[0]) != str(victim) for c in mock_chmod.call_args_list)
    assert stat.S_IMODE(victim.stat().st_mode) == 0o644


def test_module_also_loads_outside_a_package():
    """code_server_helper.py runs as a script and imports these modules absolutely.

    That is the production import path (/usr/libexec/cockpit-code-server), so the
    ImportError fallbacks must keep working for every backend module.
    """
    import importlib
    import sys

    loaded = []
    for name in ("runtime_dir", "service_manager"):
        sys.modules.pop(name, None)
        loaded.append(importlib.import_module(name))

    assert loaded[1].RUN_CODE_SERVER_BASE_DIR == service_manager.RUN_CODE_SERVER_BASE_DIR
    assert loaded[0].ensure_dir is not None
