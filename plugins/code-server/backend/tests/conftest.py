"""Shared setup for the code-server backend tests.

Production hosts have real human accounts (nils=1000, larissa=1001, test=1123),
while the test fixtures refer to an account called ``test-user`` that does not
exist on CI runners. User resolution now fails closed for unknown accounts
instead of returning a hardcoded uid, so the synthetic account is provided here
to keep the tests representative of a real host. Every *other* unknown name still
fails closed.
"""
import pwd

import pytest

FAKE_TEST_USER = pwd.struct_passwd(
    ("test-user", "x", 1001, 1001, "Test User", "/home/test-user", "/bin/bash")
)


@pytest.fixture(autouse=True)
def synthetic_test_user_account(monkeypatch):
    real_getpwnam = pwd.getpwnam

    def fake_getpwnam(name):
        if name == "test-user":
            return FAKE_TEST_USER
        return real_getpwnam(name)

    monkeypatch.setattr(pwd, "getpwnam", fake_getpwnam)
