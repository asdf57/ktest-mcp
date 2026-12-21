"""The lock of each node. ktest-api enforces the Limits of the profile, and the Bounds of the profile
bound the size of each answer."""

import anyio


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
