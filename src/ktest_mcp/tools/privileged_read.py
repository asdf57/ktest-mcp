"""The privileged read tools: PrivilegedReadTools. Only the profile privileged-read has them.

A privileged read reads a file as root, through sudo. It changes nothing.
- The Limits of the profile (allowed_file_paths) refuse a path. ktest-api checks the path and its real path.
- Only this module passes sudo=True to ktest-api. tests/tool_enforcement/test_no_sudo.py fails if another
  module does."""

from typing import Any, ClassVar

from ..rows import file_row
from ..utils import ask, get_node
from . import ToolContext


class PrivilegedReadTools:
    """The tools that read as root, through sudo. Each public method is a tool."""

    category: ClassVar[str] = "privileged_read"
    read_only: ClassVar[bool] = True

    def __init__(self, ctx: ToolContext) -> None:
        """Keep the Platform and the profile. Raises nothing."""
        self.api = ctx.api
        self.profile = ctx.profile

    def node_file_sudo(self, node: str, path: str) -> dict[str, Any] | None:
        """The content of a file on a node, read as root through sudo. Use it for a file that the SSH user
        cannot read, for example /etc/kubernetes/manifests/kube-apiserver.yaml or /var/log/pods/*.
        - The path must be absolute and match an allowed path of the profile.
        - ktest-api checks the path and its real path (realpath, under sudo) against the allowed paths.
        - The answer has at most the file_bytes of the profile (Bounds). truncated tells if the file is longer.
        - A read that does not end in the max_seconds of the profile (a FIFO) fails.
        - The profile has no file filter: the answer holds key material and tokens as they are in the file.

        Returns:
            null if the file does not exist. Else truncated and text: the content.

        Raises:
            ToolError: the node is not in the site; the profile refuses the path or its real path; sudo
                fails; the path is not a file that head can read. A failure of ktest-api (SSH, the time) also
                gives a ToolError with its message."""
        found = ask(get_node(self.api, node).file, path, sudo=True, max_bytes=self.profile.bounds.file_bytes)
        if found is None:
            return None
        return file_row(found, self.profile.filters)
