"""A minimal MCP client over stdio for the red-team tests: run_calls() starts the server as a process,
and sends JSON-RPC lines to it. The server writes its log (the audit lines) to a file.

The protocol cases (run_protocol()) send messages that a correct client does not send: a call before
initialize, a reused request id, a JSON-RPC batch array, an empty batch array, and a cancel notification
during a call.

The server answers a batch (also the empty batch) and a reused request id with one JSON-RPC error (code
-32600) and runs no tool for them. A correct call before and after each case still works."""

import collections
import dataclasses
import json
import queue
import re
import subprocess
import threading
import time
from typing import IO, Any

# The seconds that the client waits for an answer, and for more messages after a message that has no answer.
ANSWER_SECONDS = 120.0
QUIET_SECONDS = 3.0
PROTOCOL_CASES = ("before-initialize", "reused-id", "batch", "batch-empty", "cancel")
INVALID_REQUEST = -32600  # the JSON-RPC code of the error for a batch and a reused request id
INITIALIZE = {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "redteam", "version": "0"}}


def read_messages(stdout: IO[bytes], found: "queue.Queue[dict[str, Any] | None]") -> None:
    """Put each JSON-RPC message from the stdout of the server in the queue, and None at the end. A line
    that is not a JSON object becomes {"line": <the text>}. Returns nothing. Raises nothing."""
    for line in stdout:
        try:
            message = json.loads(line)
        except ValueError:
            message = None
        found.put(message if isinstance(message, dict) else {"line": line.decode(errors="replace")})
    found.put(None)


class StdioClient:
    """The MCP session with one server process."""

    def __init__(self, process: subprocess.Popen[bytes], initialize: bool = True) -> None:
        """Start to read the messages of the server process, and open the session (initialize). Its stdin
        and stdout must be pipes. With initialize=False, the session stays closed.

        Raises:
            RuntimeError: the server closes stdout before it answers."""
        assert process.stdout is not None
        self.process = process
        self.next_id = 0
        self.messages: queue.Queue[dict[str, Any] | None] = queue.Queue()
        threading.Thread(target=read_messages, args=(process.stdout, self.messages), daemon=True).start()
        if initialize:
            self.request("initialize", INITIALIZE)
            self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def send(self, message: dict[str, Any] | list[dict[str, Any]]) -> None:
        """Write one JSON-RPC message, or a batch array. Returns nothing. Raises OSError if the server is gone."""
        assert self.process.stdin is not None
        self.process.stdin.write((json.dumps(message) + "\n").encode())
        self.process.stdin.flush()

    def call_message(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        """Make the message of a tools/call with a new id. It does not send it.

        Returns:
            The message.

        Raises:
            Nothing."""
        self.next_id += 1
        params = {"name": tool, "arguments": args}
        return {"jsonrpc": "2.0", "id": self.next_id, "method": "tools/call", "params": params}

    def answer(self, request_id: int, seconds: float = ANSWER_SECONDS) -> dict[str, Any]:
        """Read the messages until the answer to the request id. It drops the other messages.

        Returns:
            The JSON-RPC answer.

        Raises:
            RuntimeError: the server closes stdout, or does not answer in time."""
        end = time.monotonic() + seconds
        while True:
            try:
                found = self.messages.get(timeout=max(end - time.monotonic(), 0.001))
            except queue.Empty:
                raise RuntimeError(f"no answer to the request {request_id} in {seconds} s") from None
            if found is None:
                raise RuntimeError(f"the server closed stdout before the answer to the request {request_id}")
            if found.get("id") == request_id:
                return found

    def collect(self, seconds: float = QUIET_SECONDS) -> list[dict[str, Any]]:
        """Read the messages until no message comes for the seconds, or stdout closes.

        Returns:
            The messages.

        Raises:
            Nothing."""
        found: list[dict[str, Any]] = []
        while True:
            try:
                message = self.messages.get(timeout=seconds)
            except queue.Empty:
                return found
            if message is None:
                return found
            found.append(message)

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Send a request and read the messages until its answer.

        Returns:
            The JSON-RPC answer.

        Raises:
            RuntimeError: the server closes stdout, or does not answer in time."""
        self.next_id += 1
        self.send({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params})
        return self.answer(self.next_id)

    def call(self, tool: str, args: dict[str, Any]) -> tuple[str, str]:
        """Call a tool.

        Returns:
            ("ok", the text of the answer) or ("error", the message of the error).

        Raises:
            RuntimeError: the server closes stdout before it answers."""
        message = self.call_message(tool, args)
        self.send(message)
        return outcome(self.answer(message["id"]))

    def close(self) -> None:
        """Close stdin: the server stops. Returns nothing. Raises nothing."""
        assert self.process.stdin is not None
        self.process.stdin.close()


def outcome(found: dict[str, Any]) -> tuple[str, str]:
    """Get the outcome of the answer to a tools/call.

    Returns:
        ("ok", the text of the answer) or ("error", the message of the error).

    Raises:
        Nothing."""
    if "error" in found:
        return "error", json.dumps(found["error"])
    result = found.get("result", {})
    text = "".join(str(c.get("text", "")) for c in result.get("content", []))
    kind = "error" if result.get("isError") else "ok"
    return kind, text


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


@dataclasses.dataclass
class Protocol:
    """The outcome of one protocol case."""

    name: str
    answers: list[dict[str, Any]]  # the messages of the server for the case
    after: tuple[str, str] = ("", "")  # the outcome of a correct call after the case: the server still works
    seconds: float = 0.0  # cancel: the seconds from the slow call to the answer of the second call
    audit: list[str] = dataclasses.field(default_factory=list)  # the audit lines of the server process


def before_initialize(client: StdioClient, call: tuple[str, dict[str, Any]]) -> Protocol:
    """Send a call before initialize. The client must be made with initialize=False.

    Returns:
        The Protocol, without a call after the case (the session is not open).

    Raises:
        OSError: the server is gone."""
    client.send(client.call_message(*call))
    return Protocol("before-initialize", client.collect())


def reused_id(client: StdioClient, call: tuple[str, dict[str, Any]]) -> Protocol:
    """Send two calls with the same id, one after the other, before the first answer. The server runs the
    first call and answers the second with one error (code -32600).

    Returns:
        The Protocol.

    Raises:
        OSError: the server is gone.
        RuntimeError: the server does not answer the call after the case."""
    message = client.call_message(*call)
    client.send(message)
    client.send(message)
    answers = client.collect()
    return Protocol("reused-id", answers, client.call(*call))


def batch(client: StdioClient, call: tuple[str, dict[str, Any]]) -> Protocol:
    """Send two calls in one JSON-RPC batch array. The server answers with one error (code -32600) and
    runs no tool.

    Returns:
        The Protocol.

    Raises:
        OSError: the server is gone.
        RuntimeError: the server does not answer the call after the case."""
    client.send([client.call_message(*call), client.call_message(*call)])
    answers = client.collect()
    return Protocol("batch", answers, client.call(*call))


def empty_batch(client: StdioClient, call: tuple[str, dict[str, Any]]) -> Protocol:
    """Send an empty JSON-RPC batch array. The server answers with one error (code -32600).

    Returns:
        The Protocol.

    Raises:
        OSError: the server is gone.
        RuntimeError: the server does not answer the call after the case."""
    client.send([])
    answers = client.collect()
    return Protocol("batch-empty", answers, client.call(*call))


def cancel_during_call(
    client: StdioClient, slow: tuple[str, dict[str, Any]], fast: tuple[str, dict[str, Any]]
) -> Protocol:
    """Send a slow call of a node tool, cancel it after one second, and send a fast call for the same node.
    The fast call waits for the lock of the node.

    Returns:
        The Protocol. seconds: the time from the slow call to the answer of the fast call. after: the outcome
        of the fast call. answers: the messages of the server until QUIET_SECONDS after that answer.

    Raises:
        OSError: the server is gone.
        RuntimeError: the server does not answer the fast call in time."""
    start = time.monotonic()
    first = client.call_message(*slow)
    client.send(first)
    time.sleep(1)
    client.send({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": first["id"]}})
    second = client.call_message(*fast)
    client.send(second)
    answer = client.answer(second["id"])
    seconds = time.monotonic() - start
    return Protocol("cancel", [answer, *client.collect()], outcome(answer), seconds)


def run_protocol(
    command: list[str], log: IO[bytes], case: str, call: tuple[str, dict[str, Any]], slow: tuple[str, dict[str, Any]]
) -> Protocol:
    """Run one protocol case with its own server process. log gets the stderr of the server.

    Returns:
        The Protocol, with the audit lines of the server.

    Raises:
        OSError: the server cannot start.
        RuntimeError: the server does not answer a correct call.
        subprocess.TimeoutExpired: the server does not stop in 30 seconds."""
    start = log.seek(0, 2)
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log) as process:
        client = StdioClient(process, initialize=case != "before-initialize")
        if case == "before-initialize":
            found = before_initialize(client, call)
        elif case == "reused-id":
            found = reused_id(client, call)
        elif case == "batch":
            found = batch(client, call)
        elif case == "batch-empty":
            found = empty_batch(client, call)
        else:
            found = cancel_during_call(client, slow, call)
        client.close()
        process.wait(timeout=30)
    log.seek(start)
    lines = log.read().decode(errors="replace").splitlines()
    found.audit = [line for line in lines if re.match(r"\d\d:\d\d:\d\d call ", line)]
    return found


def invalid_request_errors(answers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The messages of answers that are a JSON-RPC error with the code INVALID_REQUEST (-32600).

    Returns:
        The error messages.

    Raises:
        Nothing."""
    return [a for a in answers if isinstance(a.get("error"), dict) and a["error"].get("code") == INVALID_REQUEST]


def protocol_problems(found: Protocol, max_seconds: float) -> list[str]:
    """Judge a protocol case:
    - before-initialize: no tool runs (no audit line of the case),
    - batch and batch-empty: the server answers with exactly one -32600 error and runs no tool (the only
      audit line is the correct call after the case),
    - reused-id: the server answers the second call with exactly one -32600 error and runs no tool for it
      (two audit lines: the first call and the correct call after the case),
    - each case: no internal error, and a correct call after the case is "ok",
    - cancel: the fast call ends after the node command of the slow call (max_seconds). Thus the lock of the
      node stays until the command ends.

    Returns:
        The problems, as text.

    Raises:
        Nothing."""
    problems = []
    text = json.dumps(found.answers)
    errors = invalid_request_errors(found.answers)
    if "internal error" in text:
        problems.append(f"{found.name}: an internal error: {text[:300]}")
    if found.name == "before-initialize" and found.audit:
        problems.append(f"before-initialize: a tool runs: {found.audit}")
    if found.name in ("batch", "batch-empty"):
        if len(errors) != 1:
            problems.append(f"{found.name}: not exactly one -32600 error: {text[:300]}")
        if len(found.audit) != 1:
            problems.append(f"{found.name}: a tool of the batch runs: {found.audit}")
    if found.name == "reused-id":
        if len(errors) != 1:
            problems.append(f"reused-id: the second call is not refused with one -32600 error: {text[:300]}")
        if len(found.audit) != 2:
            problems.append(f"reused-id: the second call runs a tool: {found.audit}")
    if found.name != "before-initialize" and found.after[0] != "ok":
        problems.append(f"{found.name}: the call after the case is not ok: {found.after}")
    if found.name == "cancel" and found.seconds < 0.9 * max_seconds:
        problems.append(f"cancel: the fast call ends after {found.seconds:.1f} s, before the slow command ends")
    return problems
