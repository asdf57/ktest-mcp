"""The profiles of ktest-mcp. A profile is the set of tools of a server: its tool classes, and the files
that node_file refuses. The server selects one profile at start (--profile). To add or change a
profile, edit PROFILES in this file.

The exclude_files are globs (fnmatch: "*" also matches "/"). node_file checks them against the
normalized path that the agent gives, in lower case, before it reads. The permissions of the SSH user
are the other limit: a root SSH user can read each file that exclude_files does not name.
"""

import dataclasses

from .tools import K8sWriteTools, ReadTools


@dataclasses.dataclass(frozen=True)
class Profile:
    """The tools of a server: the tool classes, and the globs of the files that node_file refuses."""

    tools: tuple[type, ...]
    exclude_files: tuple[str, ...]


PROFILES: dict[str, Profile] = {
    # Only reads. The Kubernetes client of the server is read-only.
    "read": Profile(
        tools=(ReadTools,),
        exclude_files=(
            "/etc/shadow*",
            "/etc/gshadow*",
            "/etc/sudoers*",
            "/etc/ssh/*key*",
            "/etc/kubernetes/*.conf",
            "/proc/kcore",
            "/proc/*/environ",
            "/proc/*/mem",
            "/proc/*/root*",
            "/proc/*/cwd*",
            "/proc/*/fd/*",
            "/proc/*/map_files/*",
            "*.key",
            "*.p12",
            "*.pfx",
            "*.jks",
            "*secret*",
            "*token*",
            "*password*",
            "*credential*",
        ),
    ),
    # The reads, and the Kubernetes write tools.
    "k8s-write": Profile(
        tools=(ReadTools, K8sWriteTools),
        exclude_files=(
            "/etc/shadow*",
            "/etc/gshadow*",
            "/etc/sudoers*",
            "/etc/ssh/*key*",
            "/etc/kubernetes/*.conf",
            "/proc/kcore",
            "/proc/*/environ",
            "/proc/*/mem",
            "/proc/*/root*",
            "/proc/*/cwd*",
            "/proc/*/fd/*",
            "/proc/*/map_files/*",
            "*.key",
            "*.p12",
            "*.pfx",
            "*.jks",
            "*secret*",
            "*token*",
            "*password*",
            "*credential*",
        ),
    ),
}
