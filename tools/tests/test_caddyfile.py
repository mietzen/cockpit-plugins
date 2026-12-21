"""Tests for code-server Caddyfile configuration and permissions."""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CADDYFILE_PATH = (
    REPO_ROOT / "plugins" / "code-server" / "packaging" / "caddy" / "Caddyfile"
)
APP_TSX_PATH = REPO_ROOT / "plugins" / "code-server" / "src" / "App.tsx"
TMPFILES_PATH = (
    REPO_ROOT
    / "plugins"
    / "code-server"
    / "packaging"
    / "tmpfiles"
    / "cockpit-code-server.conf"
)

FORWARD_AUTH_DIRECTIVE = "forward_auth unix//run/cockpit/cockpit.sock"
FORWARD_AUTH_URI = "uri /cockpit/login"
REDIRECT_CODE_SERVER = "redir @code_server_no_slash /code-server/{re.cs_ns.uid}/ 308"
REVERSE_PROXY_TARGET = (
    "reverse_proxy unix//run/code-server/{re.cs.uid}/code-server.sock"
)
REVERSE_PROXY_FALLBACK = (
    "reverse_proxy unix//run/code-server/{re.cs.uid}/code-server.sock unix//run/code-server/{re.cs.uid}.sock"
)
EXPECTED_TMPFILES_PERM = "1777"
VALID_TOKEN_MATCHER = "@valid_token"
QUERY_TOKEN_MATCHER = "@valid_query_token"
TOKENS_ROOT_DIR = "root /run/code-server/{re.cs.uid}/tokens"
TRY_FILES_DIRECTIVE = (
    "try_files {http.request.cookie.cs_token} {http.request.uri.query.token}"
)
QUERY_TOKEN_TRY_FILES = "try_files {http.request.uri.query.token}"
FORBIDDEN_RESPONSE = 'respond "Forbidden: Invalid or missing token" 403'
BROKEN_RESPONSE_REQUIRE_MATCHER = "?token=*"
COOKIE_MAX_AGE = 604800
MAX_AGE_UPPER_BOUND = 30 * 24 * 60 * 60
SET_COOKIE_HEADER = (
    f"header {QUERY_TOKEN_MATCHER} Set-Cookie "
    '"cs_token={http.request.uri.query.token}; '
    "Path=/code-server/{re.cs.uid}/; SameSite=Lax; Secure; "
    f'Max-Age={COOKIE_MAX_AGE}"'
)


def _caddyfile() -> str:
    return CADDYFILE_PATH.read_text(encoding="utf-8")


def test_caddy_forward_auth():
    """Verify code-server route validates session via Cockpit forward_auth."""
    content = _caddyfile()

    assert FORWARD_AUTH_DIRECTIVE in content
    assert FORWARD_AUTH_URI in content


def test_caddy_slash_redirect():
    """Verify missing trailing slash redirects cleanly with 308 status."""
    content = _caddyfile()

    assert REDIRECT_CODE_SERVER in content


def test_caddy_socket_target():
    """Verify code-server reverse proxy targets per-user socket."""
    content = _caddyfile()

    assert REVERSE_PROXY_TARGET in content
    # Ensure forward_auth precedes reverse_proxy in the block
    auth_pos = content.find(FORWARD_AUTH_DIRECTIVE)
    proxy_pos = content.find(REVERSE_PROXY_TARGET)
    assert auth_pos != -1
    assert proxy_pos != -1
    assert auth_pos < proxy_pos


def test_tmpfiles_permission():
    """Verify runtime directory has sticky bit permissions for multi-user safety."""
    content = TMPFILES_PATH.read_text(encoding="utf-8")

    assert EXPECTED_TMPFILES_PERM in content


def test_caddy_socket_fallback():
    """Verify code-server reverse proxy includes fallback socket."""
    content = _caddyfile()

    assert REVERSE_PROXY_FALLBACK in content


def test_caddy_token_validation():
    """Verify code-server route enforces token auth via cookies and query param."""
    content = _caddyfile()

    assert VALID_TOKEN_MATCHER in content
    assert TOKENS_ROOT_DIR in content
    assert TRY_FILES_DIRECTIVE in content
    assert FORBIDDEN_RESPONSE in content
    assert SET_COOKIE_HEADER in content


def test_caddy_set_cookie_is_not_a_response_header_requirement():
    """Regression: 'header ?token=* ...' compiled to response.require (dead code).

    In Caddyfile syntax a '?' field prefix marks a *response header requirement*,
    so 'header ?token=* Set-Cookie ...' only ran when the upstream response
    already carried a 'token' header. code-server never sends one, so the cookie
    was never emitted by Caddy. The Set-Cookie directive must therefore be gated
    by a named request matcher instead.
    """
    content = _caddyfile()

    assert BROKEN_RESPONSE_REQUIRE_MATCHER not in content
    assert f"header {QUERY_TOKEN_MATCHER} Set-Cookie" in content
    # No unguarded/response-require Set-Cookie directive may remain.
    for line in content.splitlines():
        if "Set-Cookie" in line:
            assert line.strip().startswith(f"header {QUERY_TOKEN_MATCHER} ")


def test_caddy_set_cookie_only_when_query_token_is_valid():
    """Only a request carrying a valid ?token= query value may set the cookie.

    Cookie-authenticated requests (no token in the query) must never clobber an
    existing cookie, and an empty/junk '?token=' must not overwrite it either.
    """
    content = _caddyfile()
    lines = [line.strip() for line in content.splitlines()]

    def index_of(needle: str) -> int:
        return next(i for i, line in enumerate(lines) if line.startswith(needle))

    matcher_index = index_of(QUERY_TOKEN_MATCHER)
    matcher_block = "\n".join(lines[matcher_index : matcher_index + 4])
    assert TOKENS_ROOT_DIR in matcher_block
    assert QUERY_TOKEN_TRY_FILES in matcher_block
    # The cookie matcher must be defined before it is used, inside the same handle.
    assert matcher_index < index_of(SET_COOKIE_HEADER)


def test_caddy_set_cookie_attributes():
    """Cookie must be scoped to the matched uid path and persist across restarts."""
    cookie = SET_COOKIE_HEADER

    assert "Path=/code-server/{re.cs.uid}/" in cookie
    assert "SameSite=Lax" in cookie
    assert "Secure" in cookie
    max_age = re.search(r"Max-Age=(\d+)", _caddyfile())
    assert max_age is not None, "Set-Cookie must carry a Max-Age"
    assert 0 < int(max_age.group(1)) <= MAX_AGE_UPPER_BOUND


def test_frontend_cookie_matches_caddy_cookie():
    """App.tsx belt-and-braces cookie must mirror the Caddy-emitted attributes."""
    content = APP_TSX_PATH.read_text(encoding="utf-8")

    assert "document.cookie = `cs_token=" in content
    assert "path=/code-server/${uid}/" in content
    assert "SameSite=Lax" in content
    assert "Secure" in content
    assert f"Max-Age={COOKIE_MAX_AGE}" in content
