"""Packaging contract for the code-server boot-order fix.

The per-uid runtime directory /run/code-server/<uid> has to exist *before* the
boot-time start of code-server@.service, so the fix only works if two things
ship together:

  * the systemd drop-in that adds the ExecStartPre helper and disables the
    start rate limit, installed to /etc/systemd/system/code-server@.service.d/,
  * the helper itself in /usr/libexec/cockpit-code-server/ (0755).

These tests fail if either half is dropped from a build path again.
"""

import configparser
import os
import stat
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
PLUGIN_DIR = REPO_ROOT / "plugins" / "code-server"

DROPIN_REL = "packaging/systemd/code-server@.service.d/10-cockpit-code-server.conf"
DROPIN_PATH = PLUGIN_DIR / DROPIN_REL
HELPER_PATH = PLUGIN_DIR / "backend" / "prepare_socket_dir.py"

EXEC_PRE = "ExecStartPre=+/usr/libexec/cockpit-code-server/prepare_socket_dir.py %i"
RESTART_SEC = "10s"
DROPIN_INSTALL_DIR = "/etc/systemd/system/code-server@.service.d"
LIBEXEC_DIR = "/usr/libexec/cockpit-code-server"

BUILD_SCRIPTS = ("tools/build_deb.sh", "tools/build_deb.py", "tools/build_rpm.sh")


def test_dropin_ships_in_the_repo():
    assert DROPIN_PATH.is_file()


def test_dropin_disables_the_start_rate_limit():
    content = DROPIN_PATH.read_text(encoding="utf-8")

    assert "StartLimitIntervalSec=0" in content
    # It must be a [Unit] directive, not [Service].
    unit_section = content.split("[Unit]", 1)[1].split("\n[", 1)[0]
    assert "StartLimitIntervalSec=0" in unit_section


def test_dropin_runs_the_helper_as_root_before_start():
    content = DROPIN_PATH.read_text(encoding="utf-8")

    assert EXEC_PRE in content
    # "+" is what makes systemd ignore the upstream User= for this command.
    assert "ExecStartPre=+/" in content
    service_section = content.split("[Service]", 1)[1]
    assert EXEC_PRE in service_section


def test_dropin_is_parseable_and_keeps_systemd_defaults():
    parser = configparser.ConfigParser(interpolation=None, strict=False, allow_no_value=True)
    parser.read(DROPIN_PATH, encoding="utf-8")

    # Only the three overrides we need: everything else stays at systemd defaults.
    assert parser.get("Service", "ExecStartPre").startswith("+/usr/libexec/cockpit-code-server/")
    service_settings = [key for key, _ in parser.items("Service")]
    assert sorted(service_settings) == ["execstartpre", "restartsec"]
    unit_settings = [key for key, _ in parser.items("Unit")]
    assert unit_settings == ["startlimitintervalsec"]


def test_dropin_bounds_the_restart_loop():
    """Restart=always + StartLimitIntervalSec=0 would otherwise spin at 100 ms.

    The upstream template sets Restart=always without RestartSec, so removing the
    implicit start limit makes any persistent failure (crash loop, or a failing
    ExecStartPre such as a deleted user) restart ~10x/second forever unless the
    drop-in also raises RestartSec.
    """
    parser = configparser.ConfigParser(interpolation=None, strict=False, allow_no_value=True)
    parser.read(DROPIN_PATH, encoding="utf-8")

    assert parser.get("Service", "RestartSec") == RESTART_SEC
    assert parser.get("Unit", "StartLimitIntervalSec") == "0"


def test_no_packaging_file_makes_the_runtime_parent_world_writable():
    """1777 was the precondition for the CWE-59 attack on the root helper."""
    tmpfiles = (PLUGIN_DIR / "packaging" / "tmpfiles" / "cockpit-code-server.conf").read_text(
        encoding="utf-8"
    )
    postinst = (REPO_ROOT / "tools" / "templates" / "postinst.sh").read_text(encoding="utf-8")

    def live_lines(content):
        return [
            line
            for line in content.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]

    assert live_lines(tmpfiles) == ["d /run/code-server 0755 root root -"]
    for line in live_lines(postinst):
        assert "1777" not in line, f"postinst makes /run/code-server world-writable: {line}"
    assert "chmod 0755 /run/code-server" in postinst


def test_helper_is_executable_in_the_source_tree():
    mode = os.stat(HELPER_PATH).st_mode

    assert HELPER_PATH.is_file()
    assert stat.S_IMODE(mode) & stat.S_IXUSR, "prepare_socket_dir.py must ship 0755"
    assert HELPER_PATH.read_text(encoding="utf-8").startswith("#!/usr/bin/env python3")


@pytest.mark.parametrize("script", BUILD_SCRIPTS)
def test_every_build_path_installs_the_dropin(script):
    content = (REPO_ROOT / script).read_text(encoding="utf-8")

    assert "code-server@.service.d" in content, f"{script} does not install the unit drop-in"
    assert "10-cockpit-code-server.conf" in content


@pytest.mark.parametrize("script", BUILD_SCRIPTS)
def test_every_build_path_ships_the_helper(script):
    content = (REPO_ROOT / script).read_text(encoding="utf-8")

    # The helper is copied together with the backend/ directory, which lands in
    # /usr/libexec/cockpit-code-server/.
    assert "backend" in content
    assert LIBEXEC_DIR in content or "HELPER_DIR_NAME" in content


def test_prerm_removes_the_dropin():
    content = (REPO_ROOT / "tools" / "templates" / "prerm.sh").read_text(encoding="utf-8")

    assert f"{DROPIN_INSTALL_DIR}/10-cockpit-code-server.conf" in content


def test_helper_is_registered_in_the_security_coverage_tier():
    content = (REPO_ROOT / "tools" / "report_coverage.py").read_text(encoding="utf-8")
    security_block = content.split('"SECURITY"', 1)[1].split('"BACKEND"', 1)[0]

    assert '"prepare_socket_dir.py"' in security_block
