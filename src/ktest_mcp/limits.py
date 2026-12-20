"""The checks of the limits: a value of the agent against a limit of the profile, the rate limit of each
tool, and the lock of each node."""

import collections

import anyio
from mcp.server.mcpserver.exceptions import ToolError

TEXT_LIMIT = 200  # characters of a literal search text


def at_most(limit: int, value: int | None, what: str) -> int:
    """Check that a limit of the agent is from 1 to limit. None (the agent gives no value) is the limit
    of the profile.

    Returns:
        The value, unchanged, or limit if the value is None.

    Raises:
        ToolError: the value is less than 1 or more than limit."""
    if value is None:
        return limit
    if not 1 <= value <= limit:
        raise ToolError(f"{what} must be from 1 to {limit}")
    return value


class RateLimit:
    """At most per_minute calls of each tool in each 60 seconds (a sliding window), in this process."""

    def __init__(self, per_minute: int) -> None:
        """Keep the limit. Raises nothing."""
        self.per_minute = per_minute
        self.calls: dict[str, collections.deque[float]] = {}

    def count(self, tool: str, now: float) -> None:
        """Count one call of the tool at the time now (seconds, monotonic). Returns nothing.

        Raises:
            ToolError: the tool had per_minute calls in the last 60 seconds. The call is not counted."""
        window = self.calls.setdefault(tool, collections.deque())
        while window and now - window[0] >= 60:
            window.popleft()
        if len(window) >= self.per_minute:
            raise ToolError(f"rate limit: {self.per_minute} calls per minute")
        window.append(now)


class NodeLocks:
    """One lock for each node: a node tool runs alone on its node. The caller gives one key for each
    node: its name."""

    def __init__(self) -> None:
        """Start with no locks. Raises nothing."""
        self.locks: dict[str, anyio.Lock] = {}

    def lock(self, node: str) -> anyio.Lock:
        """Get the lock of a node. It makes the lock at the first call for the node.

        Returns:
            The lock. Raises nothing."""
        return self.locks.setdefault(node, anyio.Lock())
