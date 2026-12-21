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

    # Only the two overrides we need: everything else stays at systemd defaults.
    assert parser.get("Service", "ExecStartPre").startswith("+/usr/libexec/cockpit-code-server/")
    service_settings = [key for key, _ in parser.items("Service")]
    assert service_settings == ["execstartpre"]
    unit_settings = [key for key, _ in parser.items("Unit")]
    assert unit_settings == ["startlimitintervalsec"]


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
