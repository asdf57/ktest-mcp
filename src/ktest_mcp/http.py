"""The HTTP mode of the server: the address, the bearer token, and the checks of the Host and Origin headers."""

import argparse
import hmac
import ipaddress
import os

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send


def http_address(value: str) -> tuple[str, int]:
    """Read the value of --http: HOST:PORT, [IPv6]:PORT, or only PORT (the host is then 127.0.0.1).

    Returns:
        The host and the port.

    Raises:
        argparse.ArgumentTypeError: the port is not a number from 1 to 65535."""
    host, _, port = value.rpartition(":")
    if not port.isdigit() or not 1 <= int(port) <= 65535:
        raise argparse.ArgumentTypeError(f"{value!r}: give HOST:PORT, with a port from 1 to 65535")
    return host.removeprefix("[").removesuffix("]") or "127.0.0.1", int(port)


def loopback(host: str) -> bool:
    """Tell if a host is a loopback address or localhost.

    Returns:
        True for localhost, 127.0.0.0/8 and ::1.

    Raises:
        Nothing."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def read_token(path: str) -> str:
    """Read the bearer token from a file that only its owner can read.

    Returns:
        The token, without the white space at its ends.

    Raises:
        ValueError: the group or other users can read or write the file, or the file is empty.
        OSError: the file cannot be read."""
    mode = os.stat(path).st_mode
    if mode & 0o077:
        raise ValueError(f"{path}: the group or other users have access (mode {mode & 0o777:o}): chmod 600 the file")
    with open(path, encoding="utf-8") as f:
        token = f.read().strip()
    if not token:
        raise ValueError(f"{path}: the file is empty")
    return token


class BearerToken:
    """An ASGI middleware: each HTTP request must have the header "Authorization: Bearer <token>". Else
    the answer is 401, and no tool runs."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        """Wrap the app. Raises nothing."""
        self.app = app
        self.expected = f"Bearer {token}".encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Check the token of an HTTP request, then call the app. Returns nothing. Raises the exceptions
        of the app."""
        if scope["type"] == "http":
            got = Headers(scope=scope).get("authorization", "").encode()
            if not hmac.compare_digest(got, self.expected):
                refusal = PlainTextResponse("a bearer token is necessary", 401, {"WWW-Authenticate": "Bearer"})
                await refusal(scope, receive, send)
                return
        await self.app(scope, receive, send)


LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


def transport_security(host: str, allowed_hosts: list[str]) -> TransportSecuritySettings:
    """Make the Host and Origin checks of the MCP SDK for the bind host, the localhost forms and
    allowed_hosts (names or addresses, without a port). Each port is allowed.

    Returns:
        The settings: a request with another Host gets 421, a request with another Origin gets 403.
        A request without Origin passes.

    Raises:
        Nothing."""
    names = [f"[{h}]" if ":" in h else h for h in dict.fromkeys([host, *LOCAL_HOSTS, *allowed_hosts])]
    hosts = [form for n in names for form in (n, f"{n}:*")]
    origins = [f"{scheme}://{form}" for scheme in ("http", "https") for form in hosts]
    return TransportSecuritySettings(allowed_hosts=hosts, allowed_origins=origins)


def http_app(
    server: MCPServer, host: str, token: str | None = None, allowed_hosts: list[str] | None = None
) -> Starlette:
    """Make the ASGI app of the streamable HTTP transport, at the path /mcp. It checks the Host and the
    Origin header (transport_security). With a token, each request must send it as a bearer token.

    Returns:
        The Starlette app. It does not run yet.

    Raises:
        Nothing."""
    security = transport_security(host, allowed_hosts or [])
    app = server.streamable_http_app(host=host, transport_security=security)
    if token is not None:
        app.add_middleware(BearerToken, token=token)
    return app
