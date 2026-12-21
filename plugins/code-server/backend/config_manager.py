import os
import pwd
import secrets
from dataclasses import dataclass, asdict
from typing import Optional, Dict, Any, Tuple

AUTH_PASSWORD = "password"
AUTH_NONE = "none"
DEFAULT_BIND_ADDR = "127.0.0.1:8080"
DEFAULT_AUTH = AUTH_NONE
DEFAULT_SOCKET_MODE = "600"
PASSWORD_TOKEN_BYTES = 24

# Appended to every user-resolution failure so the caller knows how to proceed.
USER_HINT = "Pass the target account explicitly with --user <name>."

# Environment variables that identify the *calling* account, in order of trust.
# PAM_USER is set authoritatively by PAM (pam_exec hooks, e.g. session_cleanup.sh),
# SUDO_USER by sudo, and COCKPIT_USER only when a Cockpit bridge/spawn "environ"
# mapping provides it. Everything else is a guess and therefore not allowed.
TRUSTED_USER_ENV_VARS: Tuple[str, ...] = ("PAM_USER", "SUDO_USER", "COCKPIT_USER")


class UserResolutionError(Exception):
    """The target account could not be determined unambiguously.

    Guessing is forbidden: the managed code-server instance runs with
    ``auth: none``, so resolving to the wrong account hands one user another
    user's shell and filesystem.
    """


def _non_root_env_user(var: str) -> Optional[str]:
    """Return a usable user name from environment *var*, else ``None``."""
    value = (os.environ.get(var) or "").strip()
    if not value or value == "root":
        return None
    return value


@dataclass
class CodeServerConfig:
    bind_addr: Optional[str] = None
    socket: Optional[str] = None
    socket_mode: Optional[str] = DEFAULT_SOCKET_MODE
    auth: str = DEFAULT_AUTH
    password: Optional[str] = None
    hashed_password: Optional[str] = None
    cert: Any = False
    cert_key: Optional[str] = None
    disable_telemetry: bool = False
    app_name: str = "Code-Server"

    def __post_init__(self):
        # Auto-generate secure token when auth is password and no secret provided
        if self.auth == AUTH_PASSWORD and not self.password and not self.hashed_password:
            self.password = secrets.token_urlsafe(PASSWORD_TOKEN_BYTES)

    @property
    def host(self) -> str:
        if self.bind_addr and ":" in self.bind_addr:
            return self.bind_addr.split(":")[0]
        return "127.0.0.1"

    @property
    def port(self) -> int:
        if self.bind_addr and ":" in self.bind_addr:
            try:
                return int(self.bind_addr.split(":")[1])
            except ValueError:
                return 8080
        return 8080

    def to_dict(self) -> Dict[str, Any]:
        is_auth_configured = self.auth == AUTH_PASSWORD
        return {
            "bind_addr": self.bind_addr,
            "socket": self.socket,
            "socket_mode": self.socket_mode,
            "auth": self.auth,
            "cert": self.cert,
            "cert_key": self.cert_key,
            "disable_telemetry": self.disable_telemetry,
            "app_name": self.app_name,
            "host": self.host,
            "port": self.port,
            "auth_configured": is_auth_configured,
        }


def resolve_username(username: Optional[str] = None) -> str:
    """Return the account a request is for, or raise instead of guessing.

    Precedence (first match wins, then stop):

      1. explicit ``username`` argument (``--user``)
      2. ``PAM_USER``    -- authoritative for pam_exec hooks
      3. ``SUDO_USER``   -- the account sudo escalated from
      4. ``COCKPIT_USER``-- only if a Cockpit bridge/spawn passes it
      5. ``LOGNAME`` / ``USER`` -- trusted only when the value is not ``root``
      6. the literal ``root`` argument resolves to ``root``

    There is deliberately no ``/etc/passwd`` scan: returning the first human uid
    made every Cockpit session resolve to uid 1000's account (cross-user
    instance access).
    """
    if username:
        candidate = username.strip()
        if candidate and candidate != "root":
            return candidate

    for var in TRUSTED_USER_ENV_VARS:
        value = _non_root_env_user(var)
        if value:
            return value

    value = _non_root_env_user("LOGNAME") or _non_root_env_user("USER")
    if value:
        return value

    if username and username.strip() == "root":
        return "root"

    raise UserResolutionError(
        "Cannot determine the target user: no --user argument and none of "
        "PAM_USER, SUDO_USER, COCKPIT_USER, LOGNAME or USER identifies a "
        f"non-root account. {USER_HINT}"
    )


def get_user_uid(username: Optional[str] = None) -> int:
    """Return the uid of the resolved account; raise rather than default to 1000."""
    user = resolve_username(username)
    if user == "root":
        return 0
    try:
        return pwd.getpwnam(user).pw_uid
    except KeyError:
        raise UserResolutionError(
            f"No local account named {user!r}; refusing to guess a uid. {USER_HINT}"
        ) from None


def get_default_socket_path_for_user(username: Optional[str] = None) -> str:
    user = resolve_username(username)
    if user == "root":
        return "/run/code-server/0/code-server.sock"
    uid = get_user_uid(username)
    return f"/run/code-server/{uid}/code-server.sock"


def get_default_port_for_user(username: Optional[str] = None) -> int:
    user = resolve_username(username)
    if user and user != "root":
        try:
            pw = pwd.getpwnam(user)
            if pw.pw_uid >= 1000:
                return 8080 + (pw.pw_uid - 1000)
        except Exception:
            pass
    return 8080


def get_default_bind_addr_for_user(username: Optional[str] = None) -> str:
    return f"127.0.0.1:{get_default_port_for_user(username)}"


def get_user_config_path(username: Optional[str] = None) -> str:
    user = resolve_username(username)
    if user and user != "root":
        try:
            pw = pwd.getpwnam(user)
            return os.path.join(pw.pw_dir, ".config", "code-server", "config.yaml")
        except KeyError:
            pass
    home = os.environ.get("HOME", "/root")
    return os.path.join(home, ".config", "code-server", "config.yaml")


def parse_code_server_config(path: str, username: Optional[str] = None) -> CodeServerConfig:
    if not os.path.isfile(path):
        return CodeServerConfig(
            socket=get_default_socket_path_for_user(username),
            socket_mode=DEFAULT_SOCKET_MODE,
        )

    raw_data: Dict[str, Any] = {}
    has_explicit_target = False

    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or ":" not in line:
                    continue
                k, v = line.split(":", 1)
                key = k.strip().lower()
                val = v.strip().strip("'\"")

                if key == "socket":
                    raw_data["socket"] = val
                    has_explicit_target = True
                elif key == "socket-mode":
                    raw_data["socket_mode"] = val
                elif key == "bind-addr":
                    raw_data["bind_addr"] = val
                    has_explicit_target = True
                elif key == "auth":
                    raw_data["auth"] = val
                elif key == "password":
                    raw_data["password"] = val
                elif key == "hashed-password":
                    raw_data["hashed_password"] = val
                elif key == "cert":
                    if val.lower() in ("true", "1", "yes"):
                        raw_data["cert"] = True
                    elif val.lower() in ("false", "0", "no"):
                        raw_data["cert"] = False
                    else:
                        raw_data["cert"] = val
                elif key == "cert-key":
                    raw_data["cert_key"] = val
                elif key == "disable-telemetry":
                    raw_data["disable_telemetry"] = val.lower() in ("true", "1", "yes")
                elif key == "app-name":
                    raw_data["app_name"] = val
    except Exception:
        pass

    if not has_explicit_target:
        # Resolved here, not up front: an explicitly configured socket/bind-addr is
        # authoritative and must not depend on being able to resolve the account.
        raw_data["socket"] = get_default_socket_path_for_user(username)
        raw_data["socket_mode"] = DEFAULT_SOCKET_MODE

    if not raw_data.get("auth"):
        raw_data["auth"] = DEFAULT_AUTH

    return CodeServerConfig(**raw_data)


def sanitize_yaml_val(val: Optional[str]) -> str:
    if not val:
        return ""
    # Strip any newlines or carriage returns to prevent YAML injection
    return val.replace("\r", "").replace("\n", "").strip()


def ensure_user_ownership(path: str, username: Optional[str] = None) -> None:
    user = resolve_username(username)
    if not user or user == "root":
        return
    try:
        pw = pwd.getpwnam(user)
        uid = pw.pw_uid
        gid = pw.pw_gid
        user_home = pw.pw_dir

        curr = os.path.dirname(os.path.abspath(path))
        while curr and curr != user_home and curr.startswith(user_home):
            try:
                os.chown(curr, uid, gid)
                os.chmod(curr, 0o755)
            except Exception:
                pass
            curr = os.path.dirname(curr)

        if os.path.exists(path):
            os.chown(path, uid, gid)
            os.chmod(path, 0o600)
    except Exception:
        pass


def write_code_server_config(path: str, config: CodeServerConfig, username: Optional[str] = None) -> bool:
    try:
        parent_dir = os.path.dirname(path)
        os.makedirs(parent_dir, mode=0o755, exist_ok=True)

        lines = []
        if config.socket:
            clean_socket = sanitize_yaml_val(config.socket)
            clean_mode = sanitize_yaml_val(config.socket_mode) or DEFAULT_SOCKET_MODE
            lines.append(f"socket: {clean_socket}")
            lines.append(f"socket-mode: {clean_mode}")
        elif config.bind_addr:
            clean_bind = sanitize_yaml_val(config.bind_addr)
            lines.append(f"bind-addr: {clean_bind}")
        else:
            default_socket = get_default_socket_path_for_user(username)
            lines.append(f"socket: {default_socket}")
            lines.append(f"socket-mode: {DEFAULT_SOCKET_MODE}")

        raw_auth = sanitize_yaml_val(config.auth)
        clean_auth = AUTH_NONE if raw_auth == AUTH_NONE else AUTH_PASSWORD
        lines.append(f"auth: {clean_auth}")
        if config.app_name:
            lines.append(f"app-name: {sanitize_yaml_val(config.app_name)}")
        if config.password:
            lines.append(f"password: {sanitize_yaml_val(config.password)}")

        if config.hashed_password:
            lines.append(f"hashed-password: {sanitize_yaml_val(config.hashed_password)}")
        if isinstance(config.cert, str) and config.cert:
            lines.append(f"cert: {sanitize_yaml_val(config.cert)}")
            if config.cert_key:
                lines.append(f"cert-key: {sanitize_yaml_val(config.cert_key)}")
        elif config.cert:
            lines.append("cert: true")
        else:
            lines.append("cert: false")
        if config.disable_telemetry:
            lines.append("disable-telemetry: true")

        content = "\n".join(lines) + "\n"

        # Atomic write via temporary file in same directory with 0600 permissions
        temp_path = f"{path}.tmp.{os.getpid()}"
        fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, content.encode("utf-8"))
        finally:
            os.close(fd)

        os.chmod(temp_path, 0o600)

        user = resolve_username(username)
        if user and user != "root":
            try:
                pw = pwd.getpwnam(user)
                os.chown(temp_path, pw.pw_uid, pw.pw_gid)
            except Exception:
                pass

        os.replace(temp_path, path)
        ensure_user_ownership(path, username)
        return True
    except Exception:
        if "temp_path" in locals() and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except Exception:
                pass
        return False
