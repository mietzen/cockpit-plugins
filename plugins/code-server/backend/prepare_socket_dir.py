#!/usr/bin/env python3
"""Create the per-uid runtime directory code-server binds its unix socket in.

Invoked by systemd as ``ExecStartPre`` of ``code-server@<user>.service`` through
``/etc/systemd/system/code-server@.service.d/10-cockpit-code-server.conf`` and
runs as root (the drop-in uses the ``+`` prefix).

Why this exists: the upstream template unit is ``WantedBy=default.target`` and
starts at boot, *before* any Cockpit/plugin call. The plugin helper
(``ensure_user_dir_permissions`` in service_manager.py) does create
``/run/code-server/<uid>``, but only once the UI is opened. Without this helper
the boot-time start failed with

    error listen EACCES: permission denied /run/code-server/<uid>/code-server.sock

followed by ``Restart=always`` retries until systemd rate-limited the unit
("Start request repeated too quickly"), leaving the workbench unable to connect
("WebSocket close with status code 1006").

Contract: silent on success, one line on stderr and a non-zero exit whenever the
directory cannot be prepared, so the real reason lands in
``journalctl -u code-server@<user>`` instead of a bare EACCES from code-server.
"""

import os
import pwd
import sys
from typing import List, Optional

RUN_DIR = "/run/code-server"
RUN_DIR_MODE = 0o755
USER_DIR_MODE = 0o700
EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2

# Imported as backend.prepare_socket_dir from the plugin/tests, or executed
# directly by systemd (%i is the only import-free path we need): in the latter
# case Python already puts this file's directory on sys.path, so the absolute
# fallback below is what runs in production.
try:
    from .config_manager import UserResolutionError, get_user_uid
    from .runtime_dir import UnsafePathError, ensure_dir
except ImportError:
    from config_manager import UserResolutionError, get_user_uid
    from runtime_dir import UnsafePathError, ensure_dir

USAGE = "usage: prepare_socket_dir.py <user>\n"


class PrepareError(Exception):
    """The socket directory could not be prepared; the message goes to stderr."""


def resolve_target(instance: str) -> pwd.struct_passwd:
    """Resolve the unit instance (``%i``) to its passwd entry, or fail closed."""
    name = (instance or "").strip()
    if not name:
        raise PrepareError("no user name given (systemd passes the unit instance name, %i)")

    # passwd is authoritative: systemd starts code-server@<name>.service with
    # User=<name>, so <name> is the account that must own the socket directory.
    try:
        pw = pwd.getpwnam(name)
    except KeyError:
        raise PrepareError(f"no local account named {name!r}") from None

    # Cross-check with the plugin's single user normaliser. For an ordinary name
    # resolve_username() returns the argument verbatim, so this agrees with
    # passwd by construction; the check only has teeth for the "root" instance,
    # where resolve_username() ignores the argument and falls back to
    # PAM_USER/SUDO_USER/COCKPIT_USER/LOGNAME. A disagreement means the two code
    # paths would prepare different directories, so fail closed instead of
    # guessing - and get_user_uid() raises rather than defaulting to uid 1000.
    try:
        uid = get_user_uid(name)
    except UserResolutionError as exc:
        raise PrepareError(str(exc)) from None
    if uid != pw.pw_uid:
        raise PrepareError(
            f"cannot resolve user {name!r} consistently: "
            f"passwd says uid {pw.pw_uid}, plugin resolver says uid {uid}"
        )
    return pw


def prepare(instance: str) -> str:
    """Prepare the runtime directories for *instance*; return the user dir."""
    pw = resolve_target(instance)
    # ensure_dir() never follows a symlink (CWE-59): /run is a tmpfs, so the
    # directory is missing on every boot, and the window before this runs is
    # exactly when a local user could plant "/run/code-server/<uid> -> /etc".
    # A planted link therefore aborts the start instead of chowning /etc.
    try:
        ensure_dir(RUN_DIR, RUN_DIR_MODE, 0, 0)
        user_dir = os.path.join(RUN_DIR, str(pw.pw_uid))
        ensure_dir(user_dir, USER_DIR_MODE, pw.pw_uid, pw.pw_gid)
    except UnsafePathError as exc:
        raise PrepareError(str(exc)) from None
    return user_dir


def main(argv: Optional[List[str]] = None) -> int:
    args = list(sys.argv[1:]) if argv is None else [str(a) for a in argv]
    if len(args) != 1:
        sys.stderr.write(USAGE)
        return EXIT_USAGE

    try:
        prepare(args[0])
    except PrepareError as exc:
        sys.stderr.write(f"prepare_socket_dir: {exc}\n")
        return EXIT_FAILED
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
