import json
import os
import platform
import pwd
import secrets
import shutil
import subprocess
import urllib.request
from typing import Dict, Any, Iterable, List, Optional

ALLOWED_ACTIONS = {"start", "stop", "restart", "enable", "disable", "reload"}
PASSWORD_TOKEN_BYTES = 24
RUN_CODE_SERVER_BASE_DIR = "/run/code-server"
TOKEN_DIR_MODE = 0o700
TOKEN_FILE_MODE = 0o600
TOKEN_BYTES = 32
LOGINCTL_TIMEOUT_SEC = 5
# reset-failed is a local, instantaneous unit-state reset; a short timeout keeps
# a hung D-Bus from delaying the start/restart that follows it.
RESET_FAILED_TIMEOUT_SEC = 10
SERVICE_COCKPIT = "cockpit"
SESSION_ACTIVE_STATES = ("active", "online")
REASON_ACTIVE_SESSIONS = "active_sessions_exist"
REASON_ACTIVE_CLIENTS = "active_clients_exist"
REASON_STOP_FAILED = "service_stop_failed"
REASON_SERVICE_STILL_ACTIVE = "service_still_active"
REASON_CLEANUP_ERROR = "cleanup_error"

# /proc/net/unix layout, whitespace separated:
#   Num: RefCount Protocol Flags Type St Inode Path
# Field 6 (index 5) is the socket state, field 8 (index 7) the bound/peer path.
# St values (Linux v6.12): 01 = SS_UNCONNECTED (listener or bound/idle socket),
# 02 = SS_CONNECTING, 03 = SS_CONNECTED, 04 = SS_DISCONNECTING. A connected pair
# shows RefCount 3 on both endpoints; the accepted server-side socket keeps the
# bound path while the client endpoint is pathless.
PROC_NET_UNIX_PATH = "/proc/net/unix"
PROC_NET_UNIX_MAX_BYTES = 2 * 1024 * 1024
UNIX_SOCK_STATE_FIELD = 5
UNIX_SOCK_PATH_FIELD = 7
UNIX_SOCK_MIN_FIELDS = 8
UNIX_SOCK_STATE_UNCONNECTED = "01"
CODE_SERVER_SOCKET_NAME = "code-server.sock"
# $XDG_RUNTIME_DIR-relative flat socket kept for pre-#90 deployments, see the Caddyfile
CODE_SERVER_FLAT_SOCKET_NAME = "{uid}.sock"
# Only these `systemctl is-active` states prove no client can be attached any more.
# systemd 257 prints active/reloading/inactive/failed/activating/deactivating/
# maintenance/refreshing; anything else (or unreadable output) counts as active.
UNIT_INACTIVE_STATES = ("inactive", "failed")


def get_binary_info() -> Dict[str, Any]:
    binary_path = shutil.which("code-server")
    if not binary_path:
        for candidate in [
            "/usr/bin/code-server",
            "/usr/local/bin/code-server",
            "/opt/code-server/bin/code-server",
            os.path.expanduser("~/.local/bin/code-server"),
        ]:
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                binary_path = candidate
                break

    if not binary_path:
        return {"installed": False, "version": None, "path": None}

    version = None
    try:
        proc = subprocess.run(
            [binary_path, "--version"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            version = proc.stdout.strip().split("\n")[0]
    except Exception:
        pass

    return {
        "installed": True,
        "version": version or "Unknown",
        "path": binary_path,
    }
try:
    from .runtime_dir import UnsafePathError, ensure_dir as ensure_runtime_dir, is_real_dir
except ImportError:
    from runtime_dir import UnsafePathError, ensure_dir as ensure_runtime_dir, is_real_dir

try:
    from .config_manager import (
        resolve_username,
        get_default_socket_path_for_user,
        get_user_config_path,
        get_user_uid,
        parse_code_server_config,
        UserResolutionError,
    )
except ImportError:
    from config_manager import (
        resolve_username,
        get_default_socket_path_for_user,
        get_user_config_path,
        get_user_uid,
        parse_code_server_config,
        UserResolutionError,
    )


def get_or_create_user_token(username: Optional[str] = None) -> str:
    # Resolve user, uid, and gid for token paths
    user = resolve_username(username)
    uid = get_user_uid(username)
    gid = uid
    try:
        pw = pwd.getpwnam(user)
        uid = pw.pw_uid
        gid = pw.pw_gid
    except Exception:
        pass

    user_run_dir = os.path.join(RUN_CODE_SERVER_BASE_DIR, str(uid))
    tokens_dir = os.path.join(user_run_dir, "tokens")
    token_file = os.path.join(user_run_dir, "token")

    # Ensure the runtime directories exist with restricted user access. Both
    # live under names an unprivileged user can influence, so they are created
    # through the symlink-proof helper (CWE-59): a planted link is left alone
    # instead of being chmod/chown'ed, and the token files below are skipped
    # rather than written through it.
    for runtime_path, runtime_mode, runtime_uid, runtime_gid in (
        (RUN_CODE_SERVER_BASE_DIR, 0o755, 0, 0),
        (user_run_dir, TOKEN_DIR_MODE, uid, gid),
        (tokens_dir, TOKEN_DIR_MODE, uid, gid),
    ):
        try:
            ensure_runtime_dir(runtime_path, runtime_mode, runtime_uid, runtime_gid)
        except (UnsafePathError, OSError):
            # One failing path must not stop the next: they are independent.
            pass

    run_dir_ok = is_real_dir(user_run_dir)
    tokens_dir_ok = is_real_dir(tokens_dir)

    # Read existing token if present and non-empty
    token = None
    if os.path.isfile(token_file):
        try:
            with open(token_file, "r", encoding="utf-8") as f:
                candidate = f.read().strip()
            if candidate:
                token = candidate
        except Exception:
            pass

    if token:
        # Ensure validation file exists in tokens directory
        token_entry = os.path.join(tokens_dir, token)
        if tokens_dir_ok and not os.path.exists(token_entry):
            try:
                with open(token_entry, "w", encoding="utf-8") as f:
                    f.write(token)
                os.chmod(token_entry, TOKEN_FILE_MODE)
                os.chown(token_entry, uid, gid)
            except Exception:
                pass

        return token

    # Generate new cryptographically secure token
    token = secrets.token_urlsafe(TOKEN_BYTES)

    try:
        if not run_dir_ok:
            raise UnsafePathError(f"refusing {token_file}: unsafe runtime directory")
        with open(token_file, "w", encoding="utf-8") as f:
            f.write(token)
        os.chmod(token_file, TOKEN_FILE_MODE)
        os.chown(token_file, uid, gid)
    except Exception:
        pass

    # Clean old tokens from directory before writing active token
    try:
        if not tokens_dir_ok:
            raise UnsafePathError(f"refusing {tokens_dir}: unsafe token directory")
        for entry in os.listdir(tokens_dir):
            epath = os.path.join(tokens_dir, entry)
            if os.path.isfile(epath) or os.path.islink(epath):
                os.unlink(epath)
    except Exception:
        pass

    token_entry = os.path.join(tokens_dir, token)
    try:
        if not tokens_dir_ok:
            raise UnsafePathError(f"refusing {token_entry}: unsafe token directory")
        with open(token_entry, "w", encoding="utf-8") as f:
            f.write(token)
        os.chmod(token_entry, TOKEN_FILE_MODE)
        os.chown(token_entry, uid, gid)
    except Exception:
        pass

    return token


def invalidate_user_token(username: Optional[str] = None) -> bool:
    # Resolve target user and UID
    uid = get_user_uid(username)
    user_run_dir = os.path.join(RUN_CODE_SERVER_BASE_DIR, str(uid))
    tokens_dir = os.path.join(user_run_dir, "tokens")
    token_file = os.path.join(user_run_dir, "token")

    # Remove single token file if present
    if os.path.isfile(token_file) or os.path.islink(token_file):
        try:
            os.unlink(token_file)
        except Exception:
            pass

    # Remove all entries in tokens directory
    if os.path.isdir(tokens_dir):
        try:
            for entry in os.listdir(tokens_dir):
                epath = os.path.join(tokens_dir, entry)
                if os.path.isfile(epath) or os.path.islink(epath):
                    os.unlink(epath)
        except Exception:
            pass

    return True


def has_active_cockpit_sessions(username: str) -> bool:
    # List active logind sessions using loginctl
    try:
        proc = subprocess.run(
            ["loginctl", "list-sessions", "--no-legend"],
            capture_output=True,
            text=True,
            timeout=LOGINCTL_TIMEOUT_SEC,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return False
    except Exception:
        return False

    resolved_user = resolve_username(username)
    for line in proc.stdout.strip().splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue

        session_id = parts[0]
        session_user = parts[2]
        if session_user != resolved_user and session_user != username:
            continue

        # Inspect session properties for Cockpit service and active state
        try:
            show_proc = subprocess.run(
                ["loginctl", "show-session", session_id, "-p", "Service", "-p", "State"],
                capture_output=True,
                text=True,
                timeout=LOGINCTL_TIMEOUT_SEC,
            )
            if show_proc.returncode != 0:
                continue

            props = {}
            for prop_line in show_proc.stdout.strip().splitlines():
                if "=" in prop_line:
                    k, v = prop_line.split("=", 1)
                    props[k.strip()] = v.strip()

            is_cockpit = props.get("Service") == SERVICE_COCKPIT
            is_active = props.get("State") in SESSION_ACTIVE_STATES
            if is_cockpit and is_active:
                return True
        except Exception:
            continue

    return False


def get_code_server_socket_paths(username: Optional[str] = None) -> List[str]:
    # Candidate unix sockets backing this user's code-server instance
    paths: List[str] = []

    def _add(path: Optional[str]) -> None:
        if path and path not in paths:
            paths.append(path)

    try:
        user = resolve_username(username)
    except Exception:
        user = None

    uid: Optional[int] = None
    if user != "root":
        try:
            uid = get_user_uid(username)
        except Exception:
            uid = None

        try:
            _add(get_default_socket_path_for_user(username))
        except Exception:
            pass
        if uid is not None:
            _add(
                os.path.join(
                    RUN_CODE_SERVER_BASE_DIR,
                    str(uid),
                    CODE_SERVER_SOCKET_NAME,
                )
            )
        if user:
            # Per-username socket variant written by code-server@.service drop-ins
            _add(os.path.join(RUN_CODE_SERVER_BASE_DIR, user, CODE_SERVER_SOCKET_NAME))
    else:
        uid = 0
        _add(os.path.join(RUN_CODE_SERVER_BASE_DIR, "0", CODE_SERVER_SOCKET_NAME))

    if uid is not None:
        # Flat legacy path still proxied by packaging/caddy/Caddyfile (pre-#90 default)
        _add(os.path.join(RUN_CODE_SERVER_BASE_DIR, CODE_SERVER_FLAT_SOCKET_NAME.format(uid=uid)))

    # The socket path actually configured for this user (custom paths, #109 transitions)
    try:
        config_path = get_user_config_path(username)
        _add(parse_code_server_config(config_path, username).socket)
    except Exception:
        pass

    return paths


def _read_proc_net_unix(path: Optional[str] = None) -> str:
    # Refuse to reason about a truncated kernel socket table: rows come in hash-bucket
    # order, so a client row can land anywhere in the file. A capped read could hide it
    # and make the caller believe nobody is connected (fail-open). Read one byte past
    # the cap instead and raise, which the caller treats as "clients may be connected".
    target = path or PROC_NET_UNIX_PATH
    with open(target, "rb") as handle:
        raw = handle.read(PROC_NET_UNIX_MAX_BYTES + 1)
    if len(raw) > PROC_NET_UNIX_MAX_BYTES:
        raise ValueError(
            f"{target} exceeds {PROC_NET_UNIX_MAX_BYTES} bytes; refusing to trust a "
            "truncated socket table"
        )
    return raw.decode("utf-8", errors="replace")


def count_unix_socket_clients(proc_net_unix_text: str, socket_paths: Iterable[str]) -> int:
    # Count connected endpoints bound to any of the given socket paths
    wanted = {path for path in socket_paths if path}
    if not wanted:
        return 0

    clients = 0
    for line in proc_net_unix_text.splitlines():
        fields = line.split()
        if len(fields) < UNIX_SOCK_MIN_FIELDS:
            # Header line or unnamed (pathless) socket, e.g. the client endpoint
            continue
        if fields[UNIX_SOCK_STATE_FIELD] == UNIX_SOCK_STATE_UNCONNECTED:
            # Listener or bound/idle socket: nobody is attached to it
            continue
        if fields[UNIX_SOCK_PATH_FIELD] in wanted:
            clients += 1

    return clients


def code_server_has_live_clients(username: Optional[str] = None) -> bool:
    # Detect live clients on the user's code-server unix socket (pure Python, no `ss`)
    try:
        socket_paths = get_code_server_socket_paths(username)
        proc_net_unix = _read_proc_net_unix()
        return count_unix_socket_clients(proc_net_unix, socket_paths) > 0
    except Exception:
        # Fail-safe: unable to prove that nobody is connected
        return True


def is_code_server_unit_active(username: Optional[str] = None) -> bool:
    # True unless systemd proves that the user's code-server unit is not active
    unit_name = get_service_unit_name(username)
    try:
        proc = subprocess.run(
            ["systemctl", "is-active", unit_name],
            capture_output=True,
            text=True,
            timeout=LOGINCTL_TIMEOUT_SEC,
        )
    except Exception:
        # Fail-safe: unverifiable state must not lead to token deletion
        return True

    output = (proc.stdout or "").strip().splitlines()
    state = output[0].strip() if output and output[0].strip() else ""
    if not state:
        return True

    return state not in UNIT_INACTIVE_STATES


def cleanup_user_session(username: str) -> Dict[str, Any]:
    try:
        return _cleanup_user_session(username)
    except Exception as e:
        # Fail-safe: never invalidate a token from an unexpected code path
        return {
            "cleaned": False,
            "reason": REASON_CLEANUP_ERROR,
            "error": str(e),
            "token_invalidated": False,
        }


def _cleanup_user_session(username: str) -> Dict[str, Any]:
    # A live workbench/client owns the shared service: touching it kills the session
    if code_server_has_live_clients(username):
        return {
            "cleaned": False,
            "reason": REASON_ACTIVE_CLIENTS,
        }

    # Another Cockpit session of this user is still logged in
    if has_active_cockpit_sessions(username):
        return {
            "cleaned": False,
            "reason": REASON_ACTIVE_SESSIONS,
        }

    # No consumer left: stop the unit first, release the token only afterwards
    stop_result = manage_service("stop", username)
    if not stop_result.get("success"):
        return {
            "cleaned": False,
            "reason": REASON_STOP_FAILED,
            "error": stop_result.get("error"),
            "token_invalidated": False,
        }

    # Guard: never revoke a token while the unit can still accept clients
    if is_code_server_unit_active(username):
        return {
            "cleaned": False,
            "reason": REASON_SERVICE_STILL_ACTIVE,
            "error": "code-server unit is still active; token preserved",
            "token_invalidated": False,
        }

    invalidate_user_token(username)
    return {
        "cleaned": True,
        "token_invalidated": True,
        "service_stopped": True,
    }


def get_service_unit_name(username: Optional[str] = None) -> str:
    user = resolve_username(username)
    if user and user != "root":
        return f"code-server@{user}.service"
    return "code-server@root.service"


def get_service_status(username: Optional[str] = None) -> Dict[str, Any]:
    unit_name = get_service_unit_name(username)
    status: Dict[str, Any] = {
        "unit": unit_name,
        "active": False,
        "state": "inactive",
        "enabled": False,
        "pid": None,
        "started_at": None,
    }
    sock_path = get_default_socket_path_for_user(username)
    status["socket_ready"] = os.path.exists(sock_path)

    try:
        proc = subprocess.run(
            [
                "systemctl",
                "show",
                unit_name,
                "--property=ActiveState,UnitFileState,MainPID,ExecMainStartTimestamp",
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                if "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip()

                if k == "ActiveState":
                    status["state"] = v
                    status["active"] = v == "active"
                elif k == "UnitFileState":
                    status["enabled"] = v in ("enabled", "enabled-runtime")
                elif k == "MainPID":
                    try:
                        pid = int(v)
                        status["pid"] = pid if pid > 0 else None
                    except ValueError:
                        pass
                elif k == "ExecMainStartTimestamp":
                    status["started_at"] = v if v else None
    except Exception:
        pass

    return status


def ensure_user_dir_permissions(username: Optional[str] = None) -> None:
    user = resolve_username(username)
    if not user or user == "root":
        return
    try:
        import pwd
        pw = pwd.getpwnam(user)
        uid = pw.pw_uid
        gid = pw.pw_gid
        user_home = pw.pw_dir

        target_dirs = [
            os.path.join(user_home, ".config", "code-server"),
            os.path.join(user_home, ".local", "share", "code-server"),
            os.path.join(user_home, ".cache", "code-server"),
        ]

        for target in target_dirs:
            if os.path.exists(target):
                for root, dirs, files in os.walk(target):
                    for d in dirs:
                        dpath = os.path.join(root, d)
                        if os.path.islink(dpath):
                            # Never chmod/chown through a link the user planted
                            # inside their own tree (CWE-59).
                            continue
                        try:
                            os.chown(dpath, uid, gid)
                            os.chmod(dpath, 0o755)
                        except Exception:
                            pass
                    for f in files:
                        fpath = os.path.join(root, f)
                        if os.path.islink(fpath):
                            continue
                        try:
                            os.chown(fpath, uid, gid)
                            os.chmod(fpath, 0o600)
                        except Exception:
                            pass
                if not os.path.islink(target):
                    try:
                        os.chown(target, uid, gid)
                        os.chmod(target, 0o755)
                    except Exception:
                        pass

        # Ensure the runtime dirs exist with the right owner/mode. This runs as
        # root and <uid> is attacker-chosen, so use the symlink-proof helper:
        # a planted <uid> -> /etc must never be chmod/chown'ed (CWE-59).
        for run_path, run_mode, run_uid, run_gid in (
            (RUN_CODE_SERVER_BASE_DIR, 0o755, 0, 0),
            (os.path.join(RUN_CODE_SERVER_BASE_DIR, str(pw.pw_uid)), 0o700, uid, gid),
        ):
            try:
                ensure_runtime_dir(run_path, run_mode, run_uid, run_gid)
            except (UnsafePathError, OSError):
                pass

        cfg_dir = os.path.join(user_home, ".config", "code-server")
        os.makedirs(cfg_dir, exist_ok=True)

        cfg_file = os.path.join(cfg_dir, "config.yaml")
        try:
            try:
                from .config_manager import (
                    parse_code_server_config,
                    write_code_server_config,
                    get_default_socket_path_for_user,
                    CodeServerConfig,
                    AUTH_PASSWORD,
                    AUTH_NONE,
                )
            except ImportError:
                from config_manager import (
                    parse_code_server_config,
                    write_code_server_config,
                    get_default_socket_path_for_user,
                    CodeServerConfig,
                    AUTH_PASSWORD,
                    AUTH_NONE,
                )
            default_sock = get_default_socket_path_for_user(user)
            if not os.path.isfile(cfg_file):
                init_cfg = CodeServerConfig(
                    socket=default_sock,
                    socket_mode="600",
                    auth=AUTH_NONE,
                    cert=False,
                    app_name="Code-Server",
                    disable_telemetry=True,
                )
                write_code_server_config(cfg_file, init_cfg, user)
            else:
                cfg = parse_code_server_config(cfg_file, user)
                changed = False
                if cfg.socket != default_sock:
                    cfg.socket = default_sock
                    cfg.socket_mode = "600"
                    cfg.bind_addr = None
                    changed = True
                if cfg.cert is not False:
                    cfg.cert = False
                    cfg.cert_key = None
                    changed = True
                if not cfg.app_name:
                    cfg.app_name = "Code-Server"
                    changed = True
                if cfg.socket and "/run/code-server" in cfg.socket and cfg.auth != AUTH_NONE:
                    cfg.auth = AUTH_NONE
                    changed = True
                if changed:
                    write_code_server_config(cfg_file, cfg, user)
        except Exception:
            pass
    except Exception:
        pass


def reset_failed_unit(unit_name: str) -> None:
    """Best-effort ``systemctl reset-failed``: never raise, never block a start.

    A unit that hit systemd's start rate limit ("Start request repeated too
    quickly") or is stuck in "failed" rejects every later start until its
    failure counter is reset, which is exactly the state our own boot-order bug
    left behind. Failures here (unknown unit, no systemd, timeout) carry no
    information the caller can act on, so they are swallowed.
    """
    try:
        subprocess.run(
            ["systemctl", "reset-failed", unit_name],
            capture_output=True,
            text=True,
            timeout=RESET_FAILED_TIMEOUT_SEC,
        )
    except Exception:
        pass


def manage_service(action: str, username: Optional[str] = None) -> Dict[str, Any]:
    if action not in ALLOWED_ACTIONS:
        return {"success": False, "error": f"Invalid action: {action}. Allowed: {list(ALLOWED_ACTIONS)}"}

    if action in ("start", "restart", "enable"):
        ensure_user_dir_permissions(username)

    if action in ("start", "restart"):
        user = resolve_username(username)
        try:
            import pwd
            pw = pwd.getpwnam(user)
            sock_path = f"/run/code-server/{pw.pw_uid}/code-server.sock"
            if os.path.exists(sock_path):
                try:
                    os.unlink(sock_path)
                except Exception:
                    pass
        except Exception:
            pass

    unit_name = get_service_unit_name(username)

    if action in ("start", "restart"):
        # Clear any "start-limit-hit" state first. A burst of failed starts -
        # the boot-time EACCES on a missing /run/code-server/<uid>, or any crash
        # loop - leaves the unit refusing further starts ("Start request
        # repeated too quickly") and a bare "systemctl start" then never
        # recovers. reset-failed is a no-op on a healthy unit, so its exit
        # status is deliberately ignored and never blocks the start attempt.
        reset_failed_unit(unit_name)

    cmd = ["systemctl", action, unit_name]

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if proc.returncode == 0:
            return {"success": True, "error": None}
        return {"success": False, "error": proc.stderr.strip() or f"systemctl {action} failed"}
    except Exception as e:
        return {"success": False, "error": str(e)}


def read_pinned_version(pkg_name: str, fallback: str) -> str:
    # Read upstream package version from plugin configuration
    candidates = [
        os.path.join(os.path.dirname(__file__), "..", "upstream.json"),
        os.path.join(os.path.dirname(__file__), "upstream.json"),
    ]
    for path in candidates:
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                for item in data.get("packages", []):
                    if item.get("name") == pkg_name and item.get("version"):
                        return item["version"]
        except Exception:
            continue

    return fallback


CODE_SERVER_UPSTREAM_VERSION = read_pinned_version("code-server", "4.139.1")
CADDY_UPSTREAM_VERSION = read_pinned_version("caddy", "2.11.7")


def install_code_server(
    version: str = CODE_SERVER_UPSTREAM_VERSION,
    username: Optional[str] = None,
) -> Dict[str, Any]:
    try:
        # Resolve and validate the caller first: an unresolvable or unknown
        # account must fail closed before apt/dnf or systemctl ever runs.
        get_user_uid(username)

        if shutil.which("apt-get"):
            cmd = ["apt-get", "install", "-y", "code-server"]
        elif shutil.which("dnf"):
            cmd = ["dnf", "install", "-y", "code-server"]
        else:
            return {"success": False, "error": "No supported package manager (apt-get or dnf) found"}

        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if proc.returncode != 0:
            return {
                "success": False,
                "error": proc.stderr.strip() or f"Package installation failed (exit {proc.returncode})",
            }

        # Enable and start service
        manage_service("enable", username)
        manage_service("start", username)

        return {
            "success": True,
            "error": None,
            "output": f"code-server v{version} installed and service started successfully",
        }

    except UserResolutionError:
        # Fail-closed resolution must reach the helper's JSON boundary instead of
        # being reported as a generic install failure.
        raise
    except Exception as e:
        return {"success": False, "error": str(e)}
