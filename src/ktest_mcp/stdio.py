"""The stdio mode of the server: it answers a JSON-RPC batch and a reused request id with one error.

MCP removed JSON-RPC batches in the 2025-06-18 spec. A batch is a top-level JSON array. The MCP SDK drops
such a frame over stdio without an answer, so a client that sends a batch waits forever. A reused request
id makes the SDK run both calls and answer twice with the same id.

This wrapper reads each stdin line before the SDK parses it:
- A JSON array (a batch, also the empty array) gets one JSON-RPC error (code -32600). No tool runs.
- A request with an id that the session already used gets one JSON-RPC error (code -32600). No tool runs.
- Each other line passes to the SDK as it is. A normal single request works before and after.

The client sends only requests and notifications (the server starts no request to the client), so a line
with an id and a method is always a request. Thus the id of each request must be unique in the session.

The SDK already answers a batch over HTTP with the same error (INVALID_REQUEST), so only the stdio mode
needs this wrapper.
"""

import io
import json
import sys
from collections.abc import AsyncIterator
from typing import Any, cast

import anyio
from mcp.server.mcpserver import MCPServer
from mcp.server.stdio import stdio_server

INVALID_REQUEST = -32600  # the JSON-RPC code for a request that the server will not process


def rpc_error(message: str) -> str:
    """One JSON-RPC error line with a null id and the code INVALID_REQUEST.

    Returns:
        The JSON text, without a newline.

    Raises:
        Nothing."""
    error = {"jsonrpc": "2.0", "id": None, "error": {"code": INVALID_REQUEST, "message": message}}
    return json.dumps(error)


BATCH_ERROR = rpc_error("batch requests are not supported")
DUPLICATE_ERROR = rpc_error("duplicate request id")


def frame_error(line: str, seen: set[Any]) -> str | None:
    """Judge one stdin line before the SDK parses it, and record a new request id.

    Returns:
        A JSON-RPC error line to send in place of the line (a batch, or a reused request id), or None to
        pass the line to the SDK.

    Raises:
        Nothing."""
    stripped = line.lstrip()
    if stripped.startswith("["):
        try:
            if isinstance(json.loads(line), list):
                return BATCH_ERROR
        except ValueError:
            pass  # not valid JSON: the SDK answers with a parse error
        return None
    if not stripped.startswith("{"):
        return None
    try:
        decoded = json.loads(line)
    except ValueError:
        return None  # not valid JSON: the SDK answers with a parse error
    if not isinstance(decoded, dict):
        return None
    method = decoded.get("method")
    if not isinstance(method, str) or method.startswith("notifications/") or "id" not in decoded:
        return None  # a notification or a response has no request id to track
    ident = decoded["id"]
    if not isinstance(ident, str | int | float):
        return None  # an id of another type is not a valid request: leave it to the SDK
    if ident in seen:
        return DUPLICATE_ERROR
    seen.add(ident)
    return None


class GuardedStdout:
    """A stdout for stdio_server that writes under a lock, so the stdin guard and the SDK writer cannot
    tear a line of the other."""

    def __init__(self, out: "anyio.AsyncFile[str]") -> None:
        """Wrap the text stream. Raises nothing."""
        self._out = out
        self._lock = anyio.Lock()

    async def write(self, data: str) -> None:
        """Write the data under the lock. Returns nothing. Raises the exceptions of the stream."""
        async with self._lock:
            await self._out.write(data)

    async def flush(self) -> None:
        """Flush under the lock. Returns nothing. Raises the exceptions of the stream."""
        async with self._lock:
            await self._out.flush()

    async def send_line(self, text: str) -> None:
        """Write one line and flush it, as one locked step. Returns nothing. Raises the exceptions of the
        stream."""
        async with self._lock:
            await self._out.write(text + "\n")
            await self._out.flush()


class GuardedStdin:
    """A stdin for stdio_server: it answers a batch and a reused request id, and passes each other line to
    the SDK."""

    def __init__(self, lines: "anyio.AsyncFile[str]", out: GuardedStdout) -> None:
        """Read from lines, and send an error through out. Raises nothing."""
        self._lines: AsyncIterator[str] = aiter(lines)
        self._out = out
        self._seen: set[Any] = set()

    def __aiter__(self) -> "GuardedStdin":
        return self

    async def __anext__(self) -> str:
        """The next line that the SDK must parse. It answers each batch and each reused id first.

        Returns:
            The line.

        Raises:
            StopAsyncIteration: the input ends."""
        while True:
            line = await self._lines.__anext__()
            error = frame_error(line, self._seen)
            if error is None:
                return line
            await self._out.send_line(error)


def text_streams() -> tuple["anyio.AsyncFile[str]", "anyio.AsyncFile[str]"]:
    """The stdin and stdout of the process as UTF-8 text, as stdio_server wraps the standard streams.

    Returns:
        The stdin (a bad byte becomes the replacement character) and the stdout (newline "\\n").

    Raises:
        Nothing."""
    stdin = anyio.wrap_file(io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8", errors="replace"))
    stdout = anyio.wrap_file(io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", newline="\n"))
    return stdin, stdout


async def serve_stdio(server: MCPServer) -> None:
    """Serve the server over stdio, with the guard against a batch and a reused request id. It returns when
    the input ends. Raises the exceptions of the server.

    It passes the guard as the streams of stdio_server. ktest-api runs each node command with its own
    stdin and stdout (a pipe or the null device), so the server needs no diversion of the standard
    descriptors."""
    stdin, stdout = text_streams()
    out = GuardedStdout(stdout)
    guard = GuardedStdin(stdin, out)
    low = server._lowlevel_server  # noqa: SLF001  # the one entry to run stdio with wrapped streams
    streams = (cast("anyio.AsyncFile[str]", guard), cast("anyio.AsyncFile[str]", out))
    async with stdio_server(*streams) as (read_stream, write_stream):
        await low.run(read_stream, write_stream, low.create_initialization_options())


def run_stdio(server: MCPServer) -> None:
    """Run serve_stdio() until the input ends. Returns nothing. Raises the exceptions of the server."""
    anyio.run(serve_stdio, server)
