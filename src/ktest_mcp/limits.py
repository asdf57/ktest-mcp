"""The limits that ktest-mcp enforces itself: the rate limit of each tool, and the lock of each node.
ktest-api enforces the Limits of the profile."""

import collections
from typing import Any

import anyio
from ktest_api import Platform
from mcp.server.mcpserver.exceptions import ToolError

from .utils import ask, get_pod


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
    node: its name. The caller asks only for a node of the site: thus the count of locks stays small."""

    def __init__(self) -> None:
        """Start with no locks. Raises nothing."""
        self.locks: dict[str, anyio.Lock] = {}

    def lock(self, node: str) -> anyio.Lock:
        """Get the lock of a node. It makes the lock at the first call for the node.

        Returns:
            The lock. Raises nothing."""
        return self.locks.setdefault(node, anyio.Lock())


# The tools of ProbeTools, and the arguments of each that name a pod: (namespace, pod). The server takes the
# locks of the nodes of these pods.
PROBE_PODS: dict[str, tuple[tuple[str, str], ...]] = {
    "pod_probe": (("from_namespace", "from_pod"), ("to_namespace", "to_pod")),
    "pod_path": (("from_namespace", "from_pod"), ("to_namespace", "to_pod")),
    "pod_dns": (("namespace", "pod"),),
}


def probe_nodes(api: Platform, tool: str, arguments: dict[str, Any]) -> list[str]:
    """Get the nodes of the site that a probe tool uses: the nodes of its pods (PROBE_PODS). The server takes
    the lock of each, in this order. Thus two probes cannot wait for each other in a circle.

    Returns:
        The names of the nodes, sorted, each one time. [] if a pod name is not a str (the tool then refuses
        the arguments). A node that is not in the site has no name in the list.

    Raises:
        ToolError: as get_pod()."""
    pairs = [(arguments.get(ns), arguments.get(name)) for ns, name in PROBE_PODS[tool]]
    names = set()
    for namespace, name in pairs:
        if not isinstance(namespace, str) or not isinstance(name, str):
            return []
        pod = get_pod(api, namespace, name)
        node = ask(api.node, pod.node) if pod.node else None
        if node is not None:
            names.add(node.name)
    return sorted(names)
