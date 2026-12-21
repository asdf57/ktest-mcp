"""A minimal MCP client over stdio for the live red-team test: run_calls() starts the server as a process,
and sends JSON-RPC lines to it. The server writes its log (the audit lines) to a file."""

import collections
import json
import subprocess
from typing import IO, Any


class StdioClient:
    """The MCP session with one server process."""

    def __init__(self, process: subprocess.Popen[bytes]) -> None:
        """Open the session (initialize) with the server process. Its stdin and stdout must be pipes.

        Raises:
            RuntimeError: the server closes stdout before it answers."""
        self.process = process
        self.next_id = 0
        self.request(
            "initialize",
            {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "redteam", "version": "0"}},
        )
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def send(self, message: dict[str, Any]) -> None:
        """Write one JSON-RPC message. Returns nothing. Raises OSError if the server is gone."""
        assert self.process.stdin is not None
        self.process.stdin.write((json.dumps(message) + "\n").encode())
        self.process.stdin.flush()

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Send a request and read the lines until its answer.

        Returns:
            The JSON-RPC answer.

        Raises:
            RuntimeError: the server closes stdout before it answers."""
        self.next_id += 1
        self.send({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params})
        assert self.process.stdout is not None
        while True:
            line = self.process.stdout.readline()
            if not line:
                raise RuntimeError(f"the server closed stdout before the answer to {method}")
            found = json.loads(line)
            if found.get("id") == self.next_id:
                return found

    def call(self, tool: str, args: dict[str, Any]) -> tuple[str, str]:
        """Call a tool.

        Returns:
            ("ok", the text of the answer) or ("error", the message of the error).

        Raises:
            RuntimeError: the server closes stdout before it answers."""
        found = self.request("tools/call", {"name": tool, "arguments": args})
        if "error" in found:
            return "error", json.dumps(found["error"])
        result = found.get("result", {})
        text = "".join(str(c.get("text", "")) for c in result.get("content", []))
        kind = "error" if result.get("isError") else "ok"
        return kind, text

    def close(self) -> None:
        """Close stdin: the server stops. Returns nothing. Raises nothing."""
        assert self.process.stdin is not None
        self.process.stdin.close()


def run_calls(
    command: list[str], calls: list[tuple[str, dict[str, Any]]], log: IO[bytes], per_server: int
) -> list[tuple[str, str]]:
    """Call the tools in order. A new server starts before a tool gets more than per_server calls: thus no
    call reaches the rate limit of the profile. log gets the stderr of each server.

    Returns:
        The outcome of each call, as StdioClient.call() gives it.

    Raises:
        OSError: a server cannot start.
        RuntimeError: a server closes stdout before an answer.
        subprocess.TimeoutExpired: a server does not stop in 30 seconds."""
    outcomes: list[tuple[str, str]] = []
    while len(outcomes) < len(calls):
        counts: collections.Counter[str] = collections.Counter()
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log) as process:
            client = StdioClient(process)
            for tool, args in calls[len(outcomes) :]:
                if counts[tool] >= per_server:
                    break
                counts[tool] += 1
                outcomes.append(client.call(tool, args))
            client.close()
            process.wait(timeout=30)
    return outcomes
