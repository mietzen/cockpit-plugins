"""Structural regression tests for the packaged Caddyfile.

code-server (the VS Code server) refuses a WebSocket upgrade unless the request's
``Origin`` header matches the ``Host`` header it receives. Our bundled Caddy
forwards the ``Host`` it got from its own client, so as soon as another reverse
proxy sits in front of the plugin and rewrites ``Host`` (in production
caddy-docker-proxy targets ``192.168.40.10:9090``), the browser's
``Origin: https://nas.cockpit.stack-dev.de`` no longer matches. code-server then
answers the upgrade with a bare 403 and the workbench dies with
"The workbench failed to connect to the server (Error: WebSocket close with
status code 1006)".

Dropping ``Origin`` on the final hop to the code-server unix socket avoids that
comparison entirely. It is safe here because the request has already passed the
``forward_auth`` check against Cockpit (session cookie, SameSite=Strict) and the
``cs_token`` gate, so only an authenticated client ever reaches the socket.

These tests parse the Caddyfile into a block tree instead of grepping it, so the
directive can only satisfy them while it lives *inside* the code-server
``reverse_proxy`` block. They need no caddy binary and never rewrite the file.
"""

from pathlib import Path

import pytest


CADDYFILE = Path(__file__).resolve().parents[2] / "packaging" / "caddy" / "Caddyfile"

EXPECTED_LOGIN_URI = "uri /cockpit/login"
EXPECTED_TOKEN_GATE = (
    "try_files {http.request.cookie.cs_token} {http.request.uri.query.token}"
)
EXPECTED_FALLBACK = 'respond "Forbidden: Invalid or missing token" 403'
CODE_SERVER_SOCKETS = "unix//run/code-server/{re.cs.uid}/code-server.sock"
COCKPIT_SOCKET = "unix//run/cockpit/cockpit.sock"


class Block:
    """One Caddyfile directive or block plus its nested children."""

    def __init__(self, tokens, line_number):
        self.tokens = tokens
        self.line_number = line_number
        self.children = []

    @property
    def text(self):
        """The directive with whitespace collapsed to single spaces."""
        return " ".join(self.tokens)

    def __repr__(self):
        return f"Block({self.text!r}, line {self.line_number})"


def _strip_comment(line):
    """Drop a trailing ``#`` comment, keeping quoted ``#`` characters intact."""
    in_quotes = False
    for index, char in enumerate(line):
        if char == '"':
            in_quotes = not in_quotes
        elif char == "#" and not in_quotes:
            return line[:index]
    return line


def _logical_lines(text):
    """Yield ``(line_number, tokens)`` for every non-blank, non-comment line."""
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        tokens = _strip_comment(raw_line).split()
        if tokens:
            yield line_number, tokens


def parse_caddyfile(text):
    """Parse Caddyfile text into an ordered list of top-level blocks.

    Only a line whose final token is a bare ``{`` opens a block, and a line that
    is exactly ``}`` closes one; placeholder braces such as
    ``{http.request.uri.query.token}`` belong to their own token and are left
    alone. Assertions here double as the balance check for the fixture.
    """
    roots = []
    stack = []
    open_lines = []

    for line_number, tokens in _logical_lines(text):
        if tokens == ["}"]:
            assert stack, f"unbalanced '}}' on line {line_number}"
            stack.pop()
            open_lines.pop()
            continue

        opens_block = tokens[-1] == "{"
        node = Block(tokens[:-1] if opens_block else tokens, line_number)
        (stack[-1].children if stack else roots).append(node)
        if opens_block:
            stack.append(node)
            open_lines.append(line_number)

    assert not stack, f"unclosed block(s) opened on line(s) {open_lines}"
    return roots


@pytest.fixture(scope="module")
def caddyfile_text():
    return CADDYFILE.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def caddyfile(caddyfile_text):
    return parse_caddyfile(caddyfile_text)


def walk(blocks, ancestors=()):
    """Yield ``(node, ancestors)`` for every node, outermost blocks first."""
    for block in blocks:
        yield block, ancestors
        yield from walk(block.children, ancestors + (block,))


def only_block(blocks, predicate, description):
    """Return the single node matching ``predicate`` or fail with a readable message."""
    matches = [block for block, _ in walk(blocks) if predicate(block)]
    assert len(matches) == 1, f"expected exactly one {description}, got {matches}"
    return matches[0]


def ancestors_of(blocks, node):
    """Return the ancestor chain of ``node``."""
    for candidate, ancestors in walk(blocks):
        if candidate is node:
            return ancestors
    raise AssertionError(f"{node} is not part of the parsed Caddyfile")


def handle_code_server_block(caddyfile):
    return only_block(
        caddyfile,
        lambda block: block.tokens == ["handle", "@code_server"],
        "handle @code_server block",
    )


def code_server_reverse_proxy(caddyfile):
    """Return the reverse_proxy block that fronts the code-server unix socket."""
    return only_block(
        caddyfile,
        lambda block: block.tokens[:1] == ["reverse_proxy"]
        and CODE_SERVER_SOCKETS in block.tokens,
        "code-server reverse_proxy block",
    )


def test_file_is_balanced_and_still_serves_9090(caddyfile_text, caddyfile):
    """Cheap structural sanity: the fixture parses and closes every brace."""
    stripped = "\n".join(_strip_comment(line) for line in caddyfile_text.splitlines())
    assert stripped.count("{") == stripped.count("}")

    site_blocks = [block for block in caddyfile if block.tokens == [":9090"]]
    assert len(site_blocks) == 1
    assert site_blocks[0].children, "the :9090 site block must not be empty"
    assert caddyfile_text.rstrip().endswith("}")


def test_origin_header_is_stripped_inside_the_code_server_reverse_proxy(caddyfile):
    """The workbench WebSocket only survives Host-rewriting proxies without Origin."""
    reverse_proxy = code_server_reverse_proxy(caddyfile)

    directives = [child.text for child in reverse_proxy.children]
    assert "header_up -Origin" in directives, (
        "the code-server reverse_proxy block must drop the Origin header; "
        f"found {directives}"
    )


def test_origin_header_is_stripped_exactly_once_in_whole_file(
    caddyfile_text, caddyfile
):
    """Guard against a stray second removal of Origin somewhere else in the file."""
    in_tree = [
        block for block, _ in walk(caddyfile) if block.text == "header_up -Origin"
    ]
    assert len(in_tree) == 1
    assert caddyfile_text.count("header_up -Origin") == 1


def test_cockpit_socket_hop_keeps_its_origin_header(caddyfile):
    """Only the code-server hop is relaxed; Cockpit's own proxy stays untouched."""
    cockpit_proxy = only_block(
        caddyfile,
        lambda block: block.tokens == ["reverse_proxy", COCKPIT_SOCKET],
        "catch-all Cockpit reverse_proxy",
    )
    assert cockpit_proxy.children == []


def test_forward_auth_still_guards_the_code_server_route(caddyfile):
    """Cockpit authentication must keep happening before the socket is reached."""
    forward_auth = only_block(
        caddyfile,
        lambda block: block.tokens[:1] == ["forward_auth"]
        and COCKPIT_SOCKET in block.tokens,
        "forward_auth block",
    )
    assert [child.text for child in forward_auth.children] == [EXPECTED_LOGIN_URI]
    assert handle_code_server_block(caddyfile) in ancestors_of(caddyfile, forward_auth)
    assert handle_code_server_block(caddyfile) in ancestors_of(
        caddyfile, code_server_reverse_proxy(caddyfile)
    )


def test_cs_token_gate_still_precedes_the_proxy(caddyfile):
    """The cookie/query token matcher is what makes unauthenticated requests fail closed."""
    token_gate = only_block(
        caddyfile,
        lambda block: block.text.startswith("try_files ")
        and "{http.request.cookie.cs_token}" in block.tokens,
        "cs_token try_files matcher",
    )
    assert token_gate.text == EXPECTED_TOKEN_GATE
    assert handle_code_server_block(caddyfile) in ancestors_of(caddyfile, token_gate)


def test_invalid_token_still_answers_403(caddyfile):
    """The fallback branch must keep rejecting requests without a valid token."""
    fallback = only_block(
        caddyfile,
        lambda block: block.text == EXPECTED_FALLBACK,
        "403 fallback response",
    )
    assert handle_code_server_block(caddyfile) in ancestors_of(caddyfile, fallback)
