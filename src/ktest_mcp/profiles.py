"""The profiles of ktest-mcp.

A profile holds each setting that decides what an agent may touch, and how much.
- The server selects one profile at start (--profile).
- The profile stays the same while the server runs.
- To change a profile, edit its entry in PROFILES in this file.

To add a profile:
1. Add an entry to PROFILES: the name and a Profile.
2. Give each field of Profile, Limits and Bounds. Profile and Bounds have no defaults. A missing field of
   Limits is no limit.
3. Select the toolsets (tools/) in tools=.
4. Keep read_only=True in Limits, unless a toolset of the profile must write.
5. Set filters: the filters of each answer, in order (filters/).
6. Start the server with --profile <name>.

A profile has three parts:
- limits: a ktest_api.Limits. ktest-api enforces it: read-only, the kinds, the file paths, the
  certificate paths and the time. The permissions of the SSH user are a second limit of the file reads.
- bounds: the Bounds. Each bounded tool gives its Bounds value to ktest-api as the size parameter of
  the call (limit=, tail=, max_bytes=). ktest-api has no size cap of its own.
- tools, filters and rate_limit: ktest-mcp uses them.
  tools decides which methods of ktest-api an agent can reach.
  filters decides which data the tools remove from the answers (filters/).

No tool reaches node.run() or netns.run(): ktest-api cannot judge an arbitrary command.

The profiles:
- read: the read tools (ReadTools). They change nothing.
- diagnose: the read tools and the probe tools (ProbeTools). A probe sends test packets between two
  pods, or one DNS query from a pod. It changes no state.
- privileged-read: the read tools and node_file_sudo (PrivilegedReadTools). node_file_sudo reads a file as
  root. The profile allows more paths (the kubeadm configs and keys). Its filters remove only
  metadata.managedFields: the secret values and the key material stay. node_sandboxes still removes the
  last-applied annotation.

Each entry of PROFILES gives each field of Profile, of Limits and of Bounds. Profile and Bounds have no defaults.
"""

import dataclasses
from typing import get_args

from ktest_api import Limits

from .filters import Filter, files, k8s
from .kinds import ReadKind
from .tools import Toolset
from .tools.privileged_read import PrivilegedReadTools
from .tools.probe import ProbeTools
from .tools.read import ReadTools


@dataclasses.dataclass(frozen=True)
class Bounds:
    """The most data of one tool call. A tool gives the value to ktest-api as the size parameter of the call.
    An argument of the agent can ask for less, never for more: bound() in utils.py. The server applies
    page_bytes, object_bytes and cache_bytes to each answer (pages.py).

    The other constants (AUDIT_VALUE in server.py, ProbeTools.MTU_MIN and ProbeTools.MTU_MAX) are not sizes
    of an answer, so they are not in Bounds."""

    list_items: int  # k8s_list, k8s_pods, k8s_nodes, k8s_events: the first objects (limit)
    file_bytes: int  # node_file, and the files of node_resources: the bytes (max_bytes)
    journal_entries: int  # node_journal, node_kernel_problems: the newest entries (tail)
    log_lines: int  # k8s_logs, node_container_logs, ci_build_log: the lines (tail)
    log_bytes: int  # k8s_logs, node_container_logs: the bytes (max_bytes)
    log_scan_bytes: int  # k8s_logs, node_container_logs with until or match: the bytes that the tool reads
    log_context: int  # k8s_logs, node_container_logs: the most lines of context before and after a match
    ci_log_bytes: int  # ci_build_log: the bytes of a build log that the tool reads (max_bytes)
    text_arg_chars: int  # each free-text argument (match of the logs and the journal, a name): the most characters
    sysctl_names: int  # node_sysctls: the most names in one call
    page_bytes: int  # each reply: a larger answer goes in pages (pages.py)
    object_bytes: int  # one item of a list, or one object without items or text (k8s_get): larger is an error
    cache_bytes: int  # the snapshots of the paged answers in the process; one answer: larger is an error


@dataclasses.dataclass(frozen=True)
class Profile:
    """The settings of a server that decide what an agent may touch, and how much."""

    tools: tuple[type[Toolset], ...]  # the toolsets (tools/): their public methods are the tools
    limits: Limits  # the guards that ktest-api enforces
    bounds: Bounds  # the most data of one tool call
    filters: tuple[Filter, ...]  # the filters of each answer, in order; (): the answers as ktest-api gives them
    rate_limit: int | None  # the most calls of each tool in each minute; None: no limit


# node_file and node_sysctls read only a path that matches one of these patterns (fnmatch: "*" also
# matches "/"). ktest-api checks the path and its real path (realpath): a symlink must also lead to a
# path that matches. Thus /sys/class/net/<if>/device/config (a symlink to a PCI device under
# /sys/devices/pci*) is refused. The list is narrow: some reads under /proc and /sys have side effects
# (an automount, a new device), and some files hold keys (/proc/sys/net/ipv4/tcp_fastopen_key).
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
    "/var/lib/kubelet/config.yaml",  # the kubelet settings: world-readable
    "/var/lib/kubelet/kubeadm-flags.env",  # the kubelet flags of kubeadm: world-readable
    "/var/log/*",
    "/proc/meminfo",
    "/proc/loadavg",
    "/proc/cpuinfo",
    "/proc/pressure/*",  # node_resources
    "/proc/net/stat/nf_conntrack",  # node_conntrack: the conntrack counters of each CPU
    # The sysctls: node_file and node_sysctls. Two files are not allowed:
    # - net/ipv4/tcp_fastopen_key holds a key. An SSH user root can read it.
    # - fs/binfmt_misc is an automount: a read mounts it. In /proc/sys/fs, only binfmt_misc starts with "b".
    "/proc/sys/net/[!i]*",  # bridge, core, netfilter, unix: each entry other than ipv4 and ipv6
    "/proc/sys/net/ipv6/*",
    "/proc/sys/net/ipv4/[!t]*",  # conf, neigh, route, ip_forward, ...: each entry other than tcp_*
    "/proc/sys/net/ipv4/tcp_[!f]*",
    "/proc/sys/net/ipv4/tcp_f[!a]*",  # tcp_fin_timeout, tcp_frto, tcp_fwmark_accept
    "/proc/sys/net/ipv4/tcp_fastopen",
    "/proc/sys/net/ipv4/tcp_fastopen_blackhole_timeout_sec",
    "/proc/sys/kernel/*",
    "/proc/sys/vm/*",
    "/proc/sys/fs/[!b]*",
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

# node_file_sudo of the profile privileged-read reads these paths as root, in addition to ALLOWED_FILE_PATHS.
# They hold key material: the profile does not remove it. "*" also matches "/": /etc/kubernetes/pki/* allows
# /etc/kubernetes/pki/etcd/ca.key. No pattern matches /var/lib/kubelet/pods/* (mounted volumes, the content of
# Secrets), /etc/shadow or /etc/sudoers. /var/log/* of ALLOWED_FILE_PATHS also matches the container logs
# (/var/log/pods/*, root only): node_file_sudo reads them as root.
PRIVILEGED_FILE_PATHS = (
    *ALLOWED_FILE_PATHS,
    "/etc/kubernetes/manifests/*.yaml",  # the static pods of kubeadm
    "/etc/kubernetes/*.conf",  # the kubeconfigs of kubeadm (admin.conf, kubelet.conf, ...)
    "/etc/kubernetes/pki/*",  # the certificates and keys of kubeadm
    "/var/lib/kubelet/pki/*",  # the certificates and keys of the kubelet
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
            max_seconds=30,
        ),
        bounds=Bounds(
            list_items=5000,
            file_bytes=65_536,
            journal_entries=1000,
            log_lines=200,
            log_bytes=1 << 20,
            log_scan_bytes=16_777_216,
            log_context=5,
            ci_log_bytes=200_000_000,
            text_arg_chars=200,
            sysctl_names=50,
            page_bytes=20_000,
            object_bytes=60_000,
            cache_bytes=33_554_432,
        ),
        filters=(k8s.FILTER_MANAGED_FIELDS, k8s.FILTER_SECRETS, files.FILTER_SECRETS),
        rate_limit=60,  # calls of each tool in each minute: one each second on average, for one agent
    ),
    # The read tools, and the probes between two pods. A probe sends test packets and changes no state.
    "diagnose": Profile(
        tools=(ReadTools, ProbeTools),
        limits=Limits(
            read_only=True,
            kinds=frozenset(get_args(ReadKind)),  # each kind of ReadKind: no Secret
            allowed_file_paths=ALLOWED_FILE_PATHS,
            allowed_certificate_paths=ALLOWED_CERTIFICATE_PATHS,
            max_seconds=30,
        ),
        bounds=Bounds(
            list_items=5000,
            file_bytes=65_536,
            journal_entries=1000,
            log_lines=200,
            log_bytes=1 << 20,
            log_scan_bytes=16_777_216,
            log_context=5,
            ci_log_bytes=200_000_000,
            text_arg_chars=200,
            sysctl_names=50,
            page_bytes=20_000,
            object_bytes=60_000,
            cache_bytes=33_554_432,
        ),
        filters=(k8s.FILTER_MANAGED_FIELDS, k8s.FILTER_SECRETS, files.FILTER_SECRETS),
        rate_limit=60,  # calls of each tool in each minute: one each second on average, for one agent
    ),
    # The read tools, and node_file_sudo: it reads a file as root. More paths, and no removal of secrets.
    "privileged-read": Profile(
        tools=(ReadTools, PrivilegedReadTools),
        limits=Limits(
            read_only=True,
            kinds=frozenset(get_args(ReadKind)),  # each kind of ReadKind: no Secret
            allowed_file_paths=PRIVILEGED_FILE_PATHS,
            allowed_certificate_paths=ALLOWED_CERTIFICATE_PATHS,
            max_seconds=30,
        ),
        bounds=Bounds(
            list_items=5000,
            file_bytes=65_536,
            journal_entries=1000,
            log_lines=200,
            log_bytes=1 << 20,
            log_scan_bytes=16_777_216,
            log_context=5,
            ci_log_bytes=200_000_000,
            text_arg_chars=200,
            sysctl_names=50,
            page_bytes=20_000,
            object_bytes=60_000,
            cache_bytes=33_554_432,
        ),
        filters=(k8s.FILTER_MANAGED_FIELDS,),  # the secret values and the key material are the data that it reads
        rate_limit=60,  # calls of each tool in each minute: one each second on average, for one agent
    ),
}
