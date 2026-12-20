"""The profiles of ktest-mcp. A profile holds each setting that decides what an agent may touch, and
how much. The server selects one profile at start (--profile). The profile stays the same while the
server runs. To add or change a profile, edit PROFILES in this file.

Each entry of PROFILES gives each field. The dataclass has no defaults.

The exclude_files are globs (fnmatch: "*" also matches "/"). node_file checks them against the
normalized path that the agent gives, in lower case, before it reads. The permissions of the SSH user
are the other limit: a root SSH user can read each file that exclude_files does not name.
"""

import dataclasses
from typing import get_args

from .redact import ReadKind
from .tools import K8sWriteTools, ReadTools


@dataclasses.dataclass(frozen=True)
class Profile:
    """The settings of a server that decide what an agent may touch, and how much. A tool call without a
    limit argument (max_items, max_entries, tail, lines) gets the max_ setting of the profile."""

    tools: tuple[type, ...]  # the tool classes
    read_only: bool  # the Kubernetes client of the server refuses each change
    file_dirs: tuple[str, ...]  # node_file reads only under these directories (each ends with "/")
    exclude_files: tuple[str, ...]  # the globs of the files that node_file refuses
    read_kinds: tuple[ReadKind, ...]  # the kinds that k8s_get and k8s_list read
    protected_namespaces: tuple[str, ...]  # the write tools change no object in these namespaces
    max_replicas: int  # the most replicas that k8s_scale sets
    max_entries: int  # the most journal entries that an agent can ask for
    max_lines: int  # the most log lines that an agent can ask for
    max_items: int  # the most items (objects, rules) that an agent can ask for
    max_pod_log_bytes: int  # k8s_logs: the API sends at most this many bytes of a pod log
    max_ci_log_bytes: int  # ci_build_log stops reading a build log after this many bytes
    max_file_bytes: int  # node_file: the most bytes of a file in one answer
    rate_limit: int | None  # the most calls of each tool in each minute; None: no limit


PROFILES: dict[str, Profile] = {
    # Only reads.
    "read": Profile(
        tools=(ReadTools,),
        read_only=True,
        file_dirs=("/etc/", "/proc/", "/sys/", "/var/log/"),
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
        read_kinds=get_args(ReadKind),  # each kind of ReadKind
        protected_namespaces=("kube-system", "kube-public", "kube-node-lease"),
        max_replicas=10,
        max_entries=1000,
        max_lines=2000,
        max_items=500,
        max_pod_log_bytes=1 << 20,
        max_ci_log_bytes=200_000_000,
        max_file_bytes=65536,
        rate_limit=None,
    ),
    # The reads, and the Kubernetes write tools.
    "k8s-write": Profile(
        tools=(ReadTools, K8sWriteTools),
        read_only=False,
        file_dirs=("/etc/", "/proc/", "/sys/", "/var/log/"),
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
        read_kinds=get_args(ReadKind),  # each kind of ReadKind
        protected_namespaces=("kube-system", "kube-public", "kube-node-lease"),
        max_replicas=10,
        max_entries=1000,
        max_lines=2000,
        max_items=500,
        max_pod_log_bytes=1 << 20,
        max_ci_log_bytes=200_000_000,
        max_file_bytes=65536,
        rate_limit=None,
    ),
}
