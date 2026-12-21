"""Tests for code-server Caddyfile configuration and permissions."""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
CADDYFILE_PATH = (
    REPO_ROOT / "plugins" / "code-server" / "packaging" / "caddy" / "Caddyfile"
)
APP_TSX_PATH = REPO_ROOT / "plugins" / "code-server" / "src" / "App.tsx"
# The cookie template lives in the pure session module; App.tsx only calls
# buildSessionCookie(), so the attribute list has exactly one home.
SESSION_TS_PATH = REPO_ROOT / "plugins" / "code-server" / "src" / "session.ts"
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
EXPECTED_TMPFILES_PERM = "0755"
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

# Shape of the JS cookie template, e.g.
#   return `cs_token=${encodeURIComponent(token)}; path=/code-server/${rawUid}/; ...`
# The uid expression inside the path may be spelled any way (uid, data.uid, a
# helper call, ...): only the contract is asserted, never one variable name.
COOKIE_TEMPLATE_RE = re.compile(r"`([^`]*)`")
# Path scoped to the code-server uid: a template expression between
# "/code-server/" and the trailing "/" - never "/" and never a bare literal.
FRONTEND_UID_SCOPED_PATH_RE = re.compile(r"/code-server/\$\{[^}]+\}/")
# uid placeholder in either language: JS "${...}" or Caddy "{re.cs.uid}".
UID_PLACEHOLDER_RE = re.compile(r"(\$\{[^}]+\}|\{re\.[^}]+\})")
CS_TOKEN_NAME = "cs_token"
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
    """Parent only, 0755 root:root - never 1777 (CWE-59 precondition)."""
    directives = [
        line
        for line in TMPFILES_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]

    assert directives == [f"d /run/code-server {EXPECTED_TMPFILES_PERM} root root -"]
    assert "1777" not in "\n".join(directives)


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


def _frontend_cookie_template() -> str:
    """The one cs_token cookie template the frontend builds."""
    content = SESSION_TS_PATH.read_text(encoding="utf-8")
    templates = COOKIE_TEMPLATE_RE.findall(content)
    token_cookies = [
        template
        for template in templates
        if template.split(";")[0].strip().startswith(f"{CS_TOKEN_NAME}=")
    ]

    assert len(token_cookies) == 1, (
        "the frontend must build exactly one "
        f"'{CS_TOKEN_NAME}=...' cookie template, found {len(token_cookies)}"
    )
    return token_cookies[0].strip()


def _cookie_attributes(template: str) -> dict:
    """Parse 'a=b; c=d; Flag' cookie text into {'a': 'b', 'flag': ''}."""
    attributes = {}
    for part in template.split(";"):
        key, _, value = part.partition("=")
        attributes[key.strip().lower()] = value.strip()
    return attributes


def _uid_path_shape(path: str) -> str:
    """Replace the uid placeholder so the JS and Caddy paths become comparable."""
    return UID_PLACEHOLDER_RE.sub("<uid>", path.strip())


def test_frontend_cookie_matches_caddy_cookie():
    """App.tsx belt-and-braces cookie must mirror the Caddy-emitted attributes.

    Asserted structurally (not by matching source spelling) so the uid may be
    expressed as ``uid``, ``data.uid`` or a helper call while every
    security-relevant attribute still has to be present.
    """
    template = _frontend_cookie_template()
    attributes = _cookie_attributes(template)

    # Invariant 1 - name: the cookie Caddy reads in try_files is the cookie JS
    # writes. A rename on either side silently breaks the workbench auth path.
    assert CS_TOKEN_NAME in attributes

    # Invariant 2 - token encoding: the value is encodeURIComponent(...) of the
    # session token, never the raw token (which may contain ';', '=' or '&').
    assert re.fullmatch(
        r"\$\{\s*encodeURIComponent\([^)]+\)\s*\}", attributes[CS_TOKEN_NAME]
    ), f"cs_token must be encodeURIComponent(<token>), got {attributes[CS_TOKEN_NAME]!r}"

    # Invariant 3 - path scoped to the uid: the cookie must never become
    # site-wide ("/") or pinned to one hardcoded account, which would hand a
    # token to another user's code-server.
    path = attributes.get("path", "")
    assert FRONTEND_UID_SCOPED_PATH_RE.fullmatch(path), (
        "cookie path must be scoped to the code-server uid, "
        f"i.e. /code-server/${{<uid expression>}}/, got {path!r}"
    )

    # Invariant 4 - the path shape must still match the Caddy Set-Cookie, so the
    # two cookies are interchangeable for the same request.
    caddy_path = re.search(r"Path=([^;]+);", SET_COOKIE_HEADER)
    assert caddy_path is not None
    assert _uid_path_shape(path) == _uid_path_shape(caddy_path.group(1))

    # Invariant 5 - SameSite=Lax and Secure, exactly as Caddy emits them.
    assert attributes.get("samesite", "").lower() == "lax"
    assert "secure" in attributes

    # Invariant 6 - persistent for the same bounded window as Caddy: a session
    # cookie here would die on browser restart and drop the workbench auth.
    assert attributes.get("max-age") == str(COOKIE_MAX_AGE), (
        f"cookie must carry Max-Age={COOKIE_MAX_AGE}, got {attributes.get('max-age')!r}"
    )

    # Invariant 7 - single source of truth: App.tsx must not hand-roll the
    # cookie string, otherwise the attributes above could drift from the one
    # actually written to the browser.
    app = APP_TSX_PATH.read_text(encoding="utf-8")
    assert "buildSessionCookie(" in app
    assert "document.cookie = `" not in app
