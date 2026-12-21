"""Symlink-proof creation/repair of the /run/code-server runtime directories.

Both call sites run as root: the boot-time ``ExecStartPre`` helper
(prepare_socket_dir.py) and the plugin helper (service_manager.py). The *names*
they create are influenced by unprivileged users:

    /run/code-server            root-owned parent
    /run/code-server/<uid>      0700, owned by that user
    /run/code-server/<uid>/tokens   inside a directory that user owns

``os.makedirs()``/``os.chmod()``/``os.chown()`` all follow symlinks (CWE-59), so
a planted ``<uid> -> /etc`` made the root helper chmod/chown the target and hand
/etc to the attacker. ``ensure_dir()`` therefore opens the directory with
``O_NOFOLLOW | O_DIRECTORY`` and applies mode/ownership to that file descriptor
(``fchmod``/``fchown``), which can never resolve through a symlink. A symlink,
a planted regular file or anything else unexpected fails closed with
``UnsafePathError`` and is left untouched.
"""

import os
import stat

# O_NOFOLLOW makes a symlink fail with ELOOP instead of being followed;
# O_DIRECTORY rejects a regular file/FIFO planted at the path; O_CLOEXEC keeps
# the descriptor out of the code-server children we may spawn later.
OPEN_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_DIRECTORY", 0)
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_CLOEXEC", 0)
)


class UnsafePathError(Exception):
    """The path is not a plain directory we may safely chmod/chown."""


def is_real_dir(path: str) -> bool:
    """True only for an existing directory that is not a symlink."""
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def ensure_dir(path: str, mode: int, uid: int, gid: int) -> str:
    """Create *path* if missing, then set *mode*/*uid*/*gid* on its descriptor.

    Idempotent: an existing directory is repaired rather than rejected, but a
    symlink or a non-directory raises UnsafePathError before any privileged
    operation runs, so nothing is ever changed through a link.
    """
    try:
        os.mkdir(path, mode)
    except FileExistsError:
        pass
    except OSError as exc:
        raise UnsafePathError(f"cannot create {path}: {exc.strerror or exc}") from None

    # Report the symlink case precisely (O_NOFOLLOW reports it as ENOTDIR on
    # Linux); the os.open() below is what enforces it atomically.
    if os.path.islink(path):
        raise UnsafePathError(f"refusing {path}: it is a symlink, not a directory")

    try:
        fd = os.open(path, OPEN_FLAGS)
    except OSError as exc:
        # ELOOP/ENOTDIR: a symlink or some other kind of file was planted there.
        raise UnsafePathError(f"refusing {path}: {exc.strerror or exc}") from None

    try:
        if not stat.S_ISDIR(os.fstat(fd).st_mode):
            raise UnsafePathError(f"refusing {path}: not a directory")
        try:
            os.fchmod(fd, mode)
            os.fchown(fd, uid, gid)
        except OSError as exc:
            raise UnsafePathError(
                f"cannot set owner/mode on {path}: {exc.strerror or exc}"
            ) from None
    finally:
        os.close(fd)

    return path
