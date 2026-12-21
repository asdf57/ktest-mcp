"""The profiles of ktest-mcp.

A profile holds each setting that decides what an agent may touch, and how much.
- The server selects one profile at start (--profile).
- The profile stays the same while the server runs.
- To add or change a profile, edit PROFILES in this file.

A profile has two parts:
- limits: a ktest_api.Limits. ktest-api enforces it: the Kubernetes requests, the file reads, the
  certificate reads, the sizes and the times. The permissions of the SSH user are a second limit of the file reads.
- tools, rate_limit and ci_log_bytes: ktest-mcp uses them.
  tools decides which methods of ktest-api an agent can reach.

No tool reaches node.run() or netns.run(): ktest-api cannot judge an arbitrary command.

The profiles:
- read: the read tools (ReadTools). They change nothing.
- diagnose: the read tools and the probe tools (ProbeTools). A probe sends test packets between two
  pods. It changes no state.

Each entry of PROFILES gives each field of Profile and of Limits. The dataclass Profile has no defaults.
"""

import dataclasses
from typing import get_args

from ktest_api import Limits

from .redact import ReadKind
from .probe import ProbeTools
from .tools import ReadTools


@dataclasses.dataclass(frozen=True)
class Profile:
    """The settings of a server that decide what an agent may touch, and how much."""

    tools: tuple[type, ...]  # the tool classes
    limits: Limits  # the guards that ktest-api enforces
    rate_limit: int | None  # the most calls of each tool in each minute; None: no limit
    ci_log_bytes: int  # ci_build_log stops reading a build log after this many bytes


# node_file reads only a path that matches one of these patterns (fnmatch: "*" also matches "/"). ktest-api
# checks the path and its real path (realpath): a symlink must also lead to a path that matches. Thus
# /sys/class/net/<if>/device/config (a symlink to a PCI device under /sys/devices/pci*) is refused. The
# list is narrow: some reads under /proc and /sys have side effects (an automount, a new device), and
# some files hold keys (/proc/sys/net/ipv4/tcp_fastopen_key).
ALLOWED_FILE_PATHS = (
    "/etc/os-release",
    "/usr/lib/os-release",  # the real path of /etc/os-release on Debian
    "/etc/hostname",
    "/etc/hosts",
    "/etc/resolv.conf",
    "/run/systemd/resolve/resolv.conf",  # the real path of /etc/resolv.conf with systemd-resolved
    "/run/systemd/resolve/stub-resolv.conf",
    "/etc/cni/net.d/*.conflist",
    "/etc/cni/net.d/*.conf",
    "/etc/containerd/config.toml",
    "/etc/systemd/system/*.service",
    "/var/log/*",
    "/proc/meminfo",
    "/proc/loadavg",
    "/proc/cpuinfo",
    "/proc/pressure/*",  # node_resources
    "/proc/sys/net/ipv4/ip_*",
    "/proc/sys/net/ipv4/conf/*",
    "/proc/sys/net/ipv6/conf/*",
    "/proc/sys/net/core/*",
    "/proc/sys/net/netfilter/*",
    "/proc/sys/net/bridge/*",
    "/sys/class/net/*",
    "/sys/devices/virtual/net/*",  # the real path of a virtual interface (veth, bridge, vxlan)
    "/sys/devices/pci*/net/*",  # the real path of a physical interface; the PCI files (config, rom) are not under net/
    "/sys/devices/system/cpu/online",  # node_resources
    "/sys/fs/cgroup/*",
)

# The certificates of a kubeadm cluster and of the kubelet. node_certificates reads each exact path of
# allowed_certificate_paths, with sudo. It skips a pattern (with "*", "?" or "["): a pattern allows only a
# real path. ktest-api reads only the subject, the issuer and the dates (openssl x509 -noout). Some of
# these files hold a private key (kubelet-client-current.pem), so they are not in ALLOWED_FILE_PATHS.
ALLOWED_CERTIFICATE_PATHS = (
    "/etc/kubernetes/pki/ca.crt",
    "/etc/kubernetes/pki/apiserver.crt",
    "/etc/kubernetes/pki/apiserver-etcd-client.crt",
    "/etc/kubernetes/pki/apiserver-kubelet-client.crt",
    "/etc/kubernetes/pki/front-proxy-ca.crt",
    "/etc/kubernetes/pki/front-proxy-client.crt",
    "/etc/kubernetes/pki/etcd/ca.crt",
    "/etc/kubernetes/pki/etcd/server.crt",
    "/etc/kubernetes/pki/etcd/peer.crt",
    "/etc/kubernetes/pki/etcd/healthcheck-client.crt",
    "/var/lib/kubelet/pki/kubelet-client-current.pem",
    "/var/lib/kubelet/pki/kubelet-client-*.pem",  # the real path of kubelet-client-current.pem
    "/var/lib/kubelet/pki/kubelet.crt",
)

PROFILES: dict[str, Profile] = {
    # Only reads.
    "read": Profile(
        tools=(ReadTools,),
        limits=Limits(
            read_only=True,
            kinds=frozenset(get_args(ReadKind)),  # each kind of ReadKind: no Secret
            allowed_file_paths=ALLOWED_FILE_PATHS,
            allowed_certificate_paths=ALLOWED_CERTIFICATE_PATHS,
            max_file_bytes=65536,
            max_items=500,
            max_entries=1000,
            max_log_bytes=1 << 20,
            max_seconds=30,
        ),
        rate_limit=None,
        ci_log_bytes=200_000_000,
    ),
    # The read tools, and the probes between two pods. A probe sends test packets and changes no state.
    "diagnose": Profile(
        tools=(ReadTools, ProbeTools),
        limits=Limits(
            read_only=True,
            kinds=frozenset(get_args(ReadKind)),  # each kind of ReadKind: no Secret
            allowed_file_paths=ALLOWED_FILE_PATHS,
            allowed_certificate_paths=ALLOWED_CERTIFICATE_PATHS,
            max_file_bytes=65536,
            max_items=500,
            max_entries=1000,
            max_log_bytes=1 << 20,
            max_seconds=30,
        ),
        rate_limit=None,
        ci_log_bytes=200_000_000,
    ),
}
