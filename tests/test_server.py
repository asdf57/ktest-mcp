"""The MCP server: its profiles and tools, the values that they refuse, and the commands that they send."""

import asyncio
import dataclasses
import datetime
import inspect
import json
import re
import threading
import time
import unittest
from collections.abc import Generator, Iterable, Iterator
from typing import Any
from unittest import mock

from _fake import PATH_PREFIX, SiteTestCase
from ktest_api import (
    Error,
    Event,
    FileContent,
    InvalidValue,
    Items,
    Journal,
    JSONError,
    K8sNode,
    Limits,
    LogLine,
    Platform,
    Refused,
    concourse,
)
from ktest_api.concourse import Build
from ktest_api.cri import Container
from ktest_api.device import Device, Mlx
from ktest_api.net import ProbeResult, TcState
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from ktest_mcp import profiles
from ktest_mcp.filters import files, k8s
from ktest_mcp.filters.k8s import LAST_APPLIED, REMOVED
from ktest_mcp.kinds import api_version
from ktest_mcp.limits import PROBE_PODS, NodeLocks, RateLimit, probe_nodes
from ktest_mcp.pages import HEADER, PAGE_TOOL, Pager
from ktest_mcp.profiles import PROFILES, Bounds, Profile
from ktest_mcp.rows import event_row, node_row, sandbox_row
from ktest_mcp.server import AUDIT_VALUE, AuditedServer, build, open_platform
from ktest_mcp.tools import ToolContext
from ktest_mcp.tools.privileged_read import PrivilegedReadTools
from ktest_mcp.tools.probe import ProbeTools
from ktest_mcp.tools.read import ReadTools
from ktest_mcp.utils import ask, plain, quantity, tool_names

READ_NAMES = set(tool_names(ReadTools))
PROBE_NAMES = set(tool_names(ProbeTools))
PRIVILEGED_NAMES = set(tool_names(PrivilegedReadTools))
# The tools with include_raw: only the Kubernetes tools, with the values removed as in k8s_get. A node tool
# has no include_raw: systemctl Environment= and the journal field _CMDLINE can hold a secret.
RAW_TOOLS = ("k8s_events", "k8s_nodes", "k8s_pods")
READ = PROFILES["read"]
T0 = datetime.datetime(2026, 12, 20, 10, 0, 0, tzinfo=datetime.UTC)
DIAGNOSE = PROFILES["diagnose"]
PRIVILEGED = PROFILES["privileged-read"]
POD_ARGS = {"from_namespace": "env", "from_pod": "p", "to_namespace": "env", "to_pod": "p"}

# The arguments of each tool for the exact commands. HostileInputTest changes one argument at a time.
BASE_ARGS: dict[str, dict[str, Any]] = {
    "nodes": {},
    "node_journal": {"node": "w1"},
    "node_file": {"node": "w1", "path": "/etc/hosts"},
    "node_processes": {"node": "w1"},
    "node_packages": {"node": "w1"},
    "node_apt_history": {"node": "w1"},
    "node_kernel_cmdline": {"node": "w1"},
    "k8s_workloads": {"kind": "Deployment"},
    "node_kernel_problems": {"node": "w1"},
    "node_journal_boots": {"node": "w1"},
    "node_resources": {"node": "w1"},
    "node_filesystems": {"node": "w1"},
    "node_certificates": {"node": "w1"},
    "node_iptables_chains": {"node": "w1"},
    "node_iptables": {"node": "w1", "chain": "INPUT"},
    "node_nftables_chains": {"node": "w1"},
    "node_nftables": {"node": "w1", "family": "ip", "table": "filter", "chain": "INPUT"},
    "node_link_stats": {"node": "w1", "interface": "eth0"},
    "k8s_kubelet_config": {"node": "w1"},
    "k8s_health": {},
    "ci_builds": {"pipeline": "p", "job": "j"},
    "node_containers": {"node": "w1"},
    "node_interfaces": {"node": "w1"},
    "node_link": {"node": "w1", "interface": "eth0"},
    "node_fdb": {"node": "w1", "interface": "eth0"},
    "node_neighbors": {"node": "w1"},
    "node_sockets": {"node": "w1"},
    "node_routes": {"node": "w1"},
    "node_route_rules": {"node": "w1"},
    "node_facts": {"node": "w1"},
    "node_devices": {"node": "w1"},
    "node_container_logs": {"node": "w1", "container": "c1"},
    "node_images": {"node": "w1"},
    "node_sandboxes": {"node": "w1"},
    "node_unit": {"node": "w1", "name": "kubelet"},
    "node_conntrack": {"node": "w1"},
    "node_modules": {"node": "w1"},
    "node_sysctls": {"node": "w1", "names": ["net.ipv4.ip_forward"]},
    "k8s_service_endpoints": {"namespace": "ns", "name": "svc"},
    "k8s_top_nodes": {},
    "k8s_top_pods": {},
    "node_units": {"node": "w1"},
    "k8s_get": {"kind": "ConfigMap", "name": "cm", "namespace": "ns"},
    "k8s_list": {"kind": "Pod", "namespace": "ns"},
    "k8s_logs": {"namespace": "ns", "pod": "p"},
    "k8s_events": {},
    "k8s_nodes": {},
    "k8s_pods": {},
    "ci_build_log": {"pipeline": "p", "job": "j", "build_number": 1},
    "pod_probe": POD_ARGS,
    "pod_path": POD_ARGS,
    "pod_dns": {"namespace": "env", "pod": "p", "name": "kubernetes.default.svc.cluster.local"},
    "node_file_sudo": {"node": "w1", "path": "/etc/hosts"},
    "result_page": {"cursor": "x", "page": 1},
}

SUDO = ["sudo", "-n", "--"]
JOURNAL = ["journalctl", "-o", "json", "--no-pager", "--output-fields=MESSAGE,_SYSTEMD_UNIT,SYSLOG_IDENTIFIER"]
CLOCK = [["date", "+%s.%N"], ["cat", "/proc/uptime"]]
PS = ["ps", "-eo", "pid=,ppid=,etimes=,stat=,comm:15=,args="]
READ_FILE = ["head", "-c", "65537", "--"]
KERNEL_PROBLEMS = (
    "blocked for more than|hung_task|Out of memory|oom-kill|Killed process|Oops|BUG:|soft lockup|hard LOCKUP|"
    "Call Trace|segfault|I/O error|EXT4-fs error|XFS.*error|nf_conntrack: table full|NETDEV WATCHDOG"
)
UNIT_FIELDS = (
    "Id,LoadState,ActiveState,SubState,Result,NRestarts,InactiveExitTimestampMonotonic,"
    "ExecMainStartTimestampMonotonic,ActiveEnterTimestampMonotonic,ActiveExitTimestampMonotonic,"
    "InactiveEnterTimestampMonotonic,MainPID,ExecMainCode,ExecMainStatus,FragmentPath"
)

# The exact commands of each read tool with BASE_ARGS on the fake site, as the node splits them.
# The certificate links of the fake node: openssl reads the real path that the limit checks.
LINKS = {
    "/var/lib/kubelet/pki/kubelet-client-current.pem": "/var/lib/kubelet/pki/kubelet-client-2026-01-01-00-00-00.pem",
}
COMMANDS: dict[str, list[list[str]]] = {
    "nodes": [],
    "node_journal": [SUDO + JOURNAL + ["--boot=0", "-n", "1000"]],
    "node_file": [["realpath", "-e", "--", "/etc/hosts"], READ_FILE + ["/etc/hosts"]],
    "node_processes": [PS],
    "node_packages": [
        ["dpkg-query", "-W", "-f", "${Package}\\t${Version}\\t${Architecture}\\t${db:Status-Abbrev}\\n", "--", "*"]
    ],
    "node_apt_history": [
        ["find", "/var/log/apt", "-maxdepth", "1", "-type", "f", "-name", "history.log*"],
        ["zcat", "-f", "--", "/var/log/apt/history.log", "/var/log/apt/history.log.1.gz"],
    ],
    "node_kernel_cmdline": [["cat", "/proc/cmdline"]],
    "k8s_workloads": [],
    "node_kernel_problems": [
        SUDO + JOURNAL + ["--boot=0", "-k", "--case-sensitive=true", "-g", KERNEL_PROBLEMS, "-n", "1000"]
    ],
    "node_journal_boots": [SUDO + ["env", "TZ=UTC", "journalctl", "--list-boots", "--no-pager"]],
    "node_resources": [
        cmd
        for f in (
            "/proc/meminfo",
            "/proc/loadavg",
            "/sys/devices/system/cpu/online",
            "/proc/pressure/cpu",
            "/proc/pressure/memory",
            "/proc/pressure/io",
        )
        for cmd in (["realpath", "-e", "--", f], READ_FILE + [f])
    ],
    "node_filesystems": [
        ["env", "LC_CTYPE=C.UTF-8", "df", "-B1", "--output=fstype,size,used,avail,itotal,iused,target,source"]
    ],
    "node_certificates": [
        cmd
        for c in READ.limits.allowed_certificate_paths or ()
        if "*" not in c
        for cmd in (
            SUDO + ["realpath", "-e", "--", c],
            SUDO + ["openssl", "x509", "-noout", "-subject", "-issuer", "-enddate", "-in", LINKS.get(c, c)],
        )
    ],
    "node_iptables_chains": [SUDO + ["iptables-save", "-t", "filter"]],
    "node_iptables": [SUDO + ["iptables-save", "-t", "filter"]],
    "node_nftables_chains": [SUDO + ["nft", "-j", "list", "ruleset"]],
    "node_nftables": [SUDO + ["nft", "-j", "list", "ruleset"]],
    "node_link_stats": [
        ["ip", "-j", "-d", "addr", "show"],
        ["ip", "-j", "-s", "-s", "link", "show", "dev", "eth0"],
        ["ethtool", "-S", "eth0"],
    ],
    "k8s_kubelet_config": [],
    "k8s_health": [],
    "ci_builds": [],
    "node_containers": [SUDO + ["crictl", "ps", "-a", "-o", "json"], *CLOCK],
    "node_interfaces": [["ip", "-j", "-d", "addr", "show"]],
    "node_link": [["ip", "-j", "-d", "addr", "show"]],
    "node_fdb": [["ip", "-j", "link", "show", "dev", "eth0"], ["bridge", "-j", "fdb", "show", "dev", "eth0"]],
    "node_neighbors": [["ip", "-j", "neigh", "show"]],
    "node_sockets": [SUDO + ["ss", "-H", "-l", "-n", "-t", "-u", "-p"]],
    "node_routes": [["ip", "-j", "route", "show", "table", "main"]],
    "node_route_rules": [["ip", "-j", "rule", "show"]],
    "node_facts": [
        ["uname", "-n", "-r", "-m"],
        ["grep", "-H", "-e", "^NAME=", "-e", "^VERSION_ID=", "-e", "^MemTotal:", "-e", "^btime ", "-e", "^[0-9]", "--"]
        + ["/etc/os-release", "/usr/lib/os-release", "/proc/meminfo", "/proc/stat", "/proc/uptime"],
        ["lscpu", "-J"],
        ["timedatectl", "show"],
        ["timeout", "-k", "1", "5", "timedatectl", "timesync-status"],
    ],
    "node_devices": [["ip", "-j", "-d", "addr", "show"], ["ls", "-1", "--", "/sys/class/net"]],
    "node_container_logs": [
        SUDO + ["crictl", "logs", "--timestamps", "--tail", "200", "--limit-bytes", "1048577", "c1"]
    ],
    "node_units": [
        ["systemctl", "list-units", "--all", "--plain", "--no-legend", "--no-pager"],
        ["systemctl", "show", "-p", UNIT_FIELDS, "--", "kubelet.service"],
    ],
    "node_images": [SUDO + ["crictl", "images", "-o", "json"]],
    "node_sandboxes": [SUDO + ["crictl", "pods", "-o", "json"], *CLOCK],
    "node_unit": [["systemctl", "show", "-p", UNIT_FIELDS, "--", "kubelet"]],
    "node_conntrack": [
        ["grep", "-H", "^", "--"]
        + ["/proc/sys/net/netfilter/nf_conntrack_count", "/proc/sys/net/netfilter/nf_conntrack_max"]
        + ["/proc/net/stat/nf_conntrack"]
    ],
    "node_modules": [["cat", "/proc/modules"]],
    "node_sysctls": [["grep", "-H", "^", "--", "/proc/sys/net/ipv4/ip_forward"]],
    "k8s_service_endpoints": [],
    "k8s_top_nodes": [],
    "k8s_top_pods": [],
    "k8s_get": [],
    "k8s_list": [],
    "k8s_logs": [],
    "k8s_events": [],
    "k8s_nodes": [],
    "k8s_pods": [],
    "ci_build_log": [],
}
# The exact API calls of each tool with BASE_ARGS, without the discovery of the kinds. A call without a
# size argument gets the bound of the profile (Bounds).
API_CALLS: dict[str, list[tuple[str, str]]] = {
    "k8s_get": [("GET", "/api/v1/namespaces/ns/configmaps/cm")],
    "k8s_list": [("GET", "/api/v1/namespaces/ns/pods?limit=5000")],
    "k8s_logs": [("GET", "/api/v1/namespaces/ns/pods/p/log?timestamps=true&tailLines=200&limitBytes=1048577")],
    "k8s_events": [("GET", "/api/v1/events?limit=5000")],
    "k8s_nodes": [("GET", "/api/v1/nodes?limit=5000")],
    "k8s_pods": [("GET", "/api/v1/pods?limit=5000")],
    "k8s_workloads": [("GET", "/apis/apps/v1/deployments?limit=5000")],
    "k8s_service_endpoints": [
        ("GET", "/api/v1/namespaces/ns/services/svc"),
        (
            "GET",
            "/apis/discovery.k8s.io/v1/namespaces/ns/endpointslices?labelSelector=kubernetes.io/service-name%3Dsvc",
        ),
    ],
    "k8s_top_nodes": [("GET", "/api/v1/nodes?limit=5000"), ("GET", "/api/v1/nodes/w1/proxy/stats/summary")],
    "k8s_kubelet_config": [("GET", "/api/v1/nodes/w1/proxy/configz")],
    "k8s_health": [("GET", "/readyz?verbose=true"), ("GET", "/livez?verbose=true")],
    "k8s_top_pods": [("GET", "/api/v1/nodes?limit=5000"), ("GET", "/api/v1/nodes/w1/proxy/stats/summary")],
}

# Values that do harm if a shell runs them, if a program takes them as an option, or if a check of
# names lets them pass.
HOSTILE = [
    "; rm -rf /",
    "--output=/etc/x",
    "../../etc/shadow",
    "$(id)",
    "a" * 100000,
    "\n",
    "'",
    "x\u202ey",  # right-to-left override
    "x\u200by",  # zero-width space
    "%2F",
    "a%2Fexec",
    "?",
    "x?watch=true",
    "#",
    ",",
    "w1,metadata.name=x",
    "-x",
    "--x",
]

# The subresources that run a command or open a connection: no read tool may reach them. The exceptions are
# the stats summary of a node (k8s_top_nodes, k8s_top_pods) and the configz of its kubelet
# (k8s_kubelet_config): NODE_PROXY.
STREAMS = ("exec", "attach", "portforward", "proxy")
NODE_PROXY = re.compile(r"/api/v1/nodes/[^/?]+/proxy/(stats/summary|configz)")


def fail() -> None:
    raise Error("node1: journalctl: no permission")


class Lines:
    """A fake LogLines of ktest-api: the lines, close() and truncated."""

    def __init__(self, lines: Iterable[str], truncated: bool = False) -> None:
        self.lines = iter(lines)
        self.truncated = truncated
        self.closed = False

    def __iter__(self) -> Iterator[str]:
        return self.lines

    def close(self) -> None:
        self.closed = True


def no_lines(*_: object, **__: object) -> Lines:
    return Lines([])


def iter_lines(lines: list[str], truncated: bool = False) -> Lines:
    return Lines(lines, truncated)


def counted(count: int, read: list[int]) -> Generator[str, None, None]:
    """count log lines; read records each line that the caller takes."""
    for i in range(1, count + 1):
        read.append(i)
        yield f"line {i}"


def hostile_value(param: str, value: str) -> Any:
    """The value for a parameter: a list for units and names, a path under /var/log for path, else the value."""
    if param in ("units", "names"):
        return [value]
    if param == "path":
        return "/var/log/" + value
    return value


def empty_values(schema: dict[str, Any]) -> list[tuple[str, Any]]:
    """The empty value of each text argument ("") and each list argument ([]) of a tool schema."""
    found = []
    for param, prop in schema.get("properties", {}).items():
        types = [prop.get("type")] + [s.get("type") for s in prop.get("anyOf", [])]
        if "string" in types:
            found.append((param, ""))
        if "array" in types:
            found.append((param, []))
    return found


def call(server: MCPServer, name: str, args: dict[str, Any]) -> Any:
    return asyncio.run(server.call_tool(name, args))


def answer(server: MCPServer, name: str, args: dict[str, Any]) -> Any:
    """The JSON value of the answer of a tool: the text of its first content block, or null without a block."""
    result = call(server, name, args)
    return json.loads(result.content[0].text) if result.content else None


def contract_errors(value: Any) -> list[str]:
    """The breaks of the result contract: null, a small object, or an object with exactly one of items (a
    list) or text (a str), beside scalar context fields that do not use a header name."""
    if value is None:
        return []
    if not isinstance(value, dict):
        return [f"not an object: {type(value).__name__}"]
    bodies = [k for k in ("items", "text") if k in value]
    if not bodies:
        return []  # a small object
    if len(bodies) > 1:
        return ["both items and text"]
    errors = []
    body = bodies[0]
    if not isinstance(value[body], list if body == "items" else str):
        errors.append(f"{body} of a wrong type")
    for key, field in value.items():
        if key == body:
            continue
        if field is not None and not isinstance(field, (str, int, bool)):
            errors.append(f"{key}: not a scalar")
        if key in HEADER and not (key == "truncated" and isinstance(field, bool)):
            errors.append(f"{key}: a header name")
    return errors


def listed(server: MCPServer) -> dict[str, Any]:
    return {t.name: t for t in asyncio.run(server.list_tools())}


def no_nodes() -> mock.Mock:
    api = mock.Mock()
    api.nodes = []
    return api


def discovery(path: str) -> bool:
    """True for a discovery call of the client: /api/v1 or /apis/<group>/<version>."""
    words = path.split("?", maxsplit=1)[0].strip("/").split("/")
    return words == ["api", "v1"] or (len(words) == 3 and words[0] == "apis")


class ProfileTest(unittest.TestCase):
    def test_the_tools(self) -> None:
        self.assertEqual(set(BASE_ARGS), READ_NAMES | PROBE_NAMES | PRIVILEGED_NAMES | {PAGE_TOOL})
        self.assertEqual(set(PROFILES), {"read", "diagnose", "privileged-read"})
        self.assertEqual(READ.tools, (ReadTools,))
        self.assertEqual(DIAGNOSE.tools, (ReadTools, ProbeTools))
        self.assertEqual(PRIVILEGED.tools, (ReadTools, PrivilegedReadTools))
        self.assertEqual(PRIVILEGED_NAMES, {"node_file_sudo"})
        secrets = (k8s.FILTER_MANAGED_FIELDS, k8s.FILTER_SECRETS, files.FILTER_SECRETS)
        self.assertEqual((READ.filters, DIAGNOSE.filters), (secrets, secrets))
        self.assertEqual(PRIVILEGED.filters, (k8s.FILTER_MANAGED_FIELDS,))
        self.assertEqual(PROBE_NAMES, {"pod_probe", "pod_path", "pod_dns"})
        self.assertEqual(set(PROBE_PODS), PROBE_NAMES)
        self.assertFalse(READ_NAMES & PROBE_NAMES)

    def test_the_profile_diagnose_adds_the_probes(self) -> None:
        with self.assertLogs("ktest_mcp") as logs:
            tools = listed(build("diagnose", DIAGNOSE, no_nodes(), ci=mock.Mock()))
        self.assertEqual(set(tools), READ_NAMES | PROBE_NAMES | {PAGE_TOOL})
        total = len(READ_NAMES) + len(PROBE_NAMES) + 1
        self.assertIn(f"profile diagnose: {total} tools ({len(READ_NAMES)} read, 3 probe, 1 page)", logs.output[-1])
        self.assertEqual(DIAGNOSE.limits, READ.limits)  # the same limits: read_only, no Secret

    def test_the_profile_read_offers_only_the_read_tools(self) -> None:
        with self.assertLogs("ktest_mcp") as logs:
            tools = listed(build("read", PROFILES["read"], no_nodes(), ci=mock.Mock()))
        self.assertEqual(set(tools), READ_NAMES | {PAGE_TOOL})
        self.assertTrue(all(t.annotations and t.annotations.read_only_hint is True for t in tools.values()))
        self.assertIn(f"profile read: {len(READ_NAMES) + 1} tools ({len(READ_NAMES)} read, 1 page)", logs.output[-1])

    def test_no_ci_tool_without_a_concourse(self) -> None:
        with self.assertLogs("ktest_mcp"):
            tools = listed(build("read", PROFILES["read"], no_nodes()))
        self.assertEqual(set(tools), READ_NAMES - {"ci_builds", "ci_build_log"} | {PAGE_TOOL})

    def test_the_limits_of_the_profile_read(self) -> None:
        limits = READ.limits
        self.assertTrue(limits.read_only)
        self.assertNotIn("Secret", limits.kinds or ())
        self.assertIn("Node", limits.kinds or ())  # the Platform lists the nodes at its start
        self.assertEqual(limits.max_seconds, 30)
        expected = {
            "list_items": 5000,
            "file_bytes": 65_536,
            "journal_entries": 1000,
            "log_lines": 200,
            "log_bytes": 1 << 20,
            "log_scan_bytes": 16_777_216,
            "log_context": 5,
            "ci_log_bytes": 200_000_000,
            "text_arg_chars": 200,
            "sysctl_names": 50,
            "page_bytes": 20_000,
            "object_bytes": 60_000,
            "cache_bytes": 33_554_432,
        }
        self.assertEqual(dataclasses.asdict(READ.bounds), expected)
        self.assertEqual(DIAGNOSE.bounds, READ.bounds)
        self.assertIn("/var/log/*", limits.allowed_file_paths or ())
        self.assertIn("/etc/kubernetes/pki/ca.crt", limits.allowed_certificate_paths or ())

    def test_each_profile_gives_each_field(self) -> None:
        self.assertTrue(all(f.default is dataclasses.MISSING for f in dataclasses.fields(Profile)))
        source = inspect.getsource(profiles)
        for name in PROFILES:
            entry = source.split(f'"{name}": Profile(', 1)[1].split("\n    ),", 1)[0]
            for f in dataclasses.fields(Profile):
                self.assertIn(f"\n        {f.name}=", entry, (name, f.name))
            for f in dataclasses.fields(Limits) + dataclasses.fields(Bounds):
                self.assertIn(f"\n            {f.name}=", entry, (name, f.name))


class PrivilegedPathTest(unittest.TestCase):
    """The file paths of the profile privileged-read, and the paths that each profile refuses."""

    NEW_PATHS = (
        "/etc/kubernetes/manifests/kube-apiserver.yaml",
        "/etc/kubernetes/admin.conf",
        "/etc/kubernetes/pki/ca.key",
        "/etc/kubernetes/pki/etcd/ca.key",
        "/var/lib/kubelet/pki/kubelet-client-current.pem",
    )
    # A container log. /var/log/* of the read list also matches it, but its directory is root only: in the
    # profile read, node_file gets "Permission denied" on a real node.
    POD_LOG = "/var/log/pods/kube-system_etcd-x_u1/etcd/0.log"
    # The paths that no profile allows: mounted volumes (the content of Secrets), the passwords, sudo.
    NEVER = (
        "/var/lib/kubelet/pods/x/volumes/kubernetes.io~secret/s/token",
        "/var/lib/kubelet/pods/x/volumes/secret",
        "/etc/shadow",
        "/etc/sudoers",
        "/etc/sudoers.d/x",
    )

    def test_the_new_paths_only_in_privileged_read(self) -> None:
        for path in self.NEW_PATHS:
            self.assertIsNone(PRIVILEGED.limits.path_refusal(path, "allowed_file_paths"), path)
            self.assertIsNotNone(READ.limits.path_refusal(path, "allowed_file_paths"), path)
        self.assertIsNone(PRIVILEGED.limits.path_refusal(self.POD_LOG, "allowed_file_paths"))

    def test_no_profile_allows_the_volumes_of_pods_shadow_or_sudoers(self) -> None:
        for name, profile in PROFILES.items():
            for path in self.NEVER:
                self.assertIsNotNone(profile.limits.path_refusal(path, "allowed_file_paths"), (name, path))

    def test_the_kubelet_settings_in_each_profile(self) -> None:
        for name, profile in PROFILES.items():
            for path in ("/var/lib/kubelet/config.yaml", "/var/lib/kubelet/kubeadm-flags.env"):
                self.assertIsNone(profile.limits.path_refusal(path, "allowed_file_paths"), (name, path))

    def test_privileged_read_has_the_read_list_and_the_bounds_of_read(self) -> None:
        self.assertTrue(set(READ.limits.allowed_file_paths or ()) <= set(PRIVILEGED.limits.allowed_file_paths or ()))
        self.assertEqual(PRIVILEGED.limits.allowed_certificate_paths, READ.limits.allowed_certificate_paths)
        self.assertEqual((PRIVILEGED.bounds, PRIVILEGED.rate_limit), (READ.bounds, READ.rate_limit))
        self.assertEqual((PRIVILEGED.limits.read_only, PRIVILEGED.limits.kinds), (True, READ.limits.kinds))


class ReadOnlyWiredTest(SiteTestCase):
    """The Limits of the profile reach the Platform of the server."""

    def options(self, known_hosts: str | None = None) -> mock.Mock:
        return mock.Mock(
            inventory=self.inventory,
            kubeconfig=self.kubeconfig,
            ssh_key=None,
            context=None,
            user=None,
            profile="read",
            known_hosts=known_hosts,
        )

    def node_commands(self) -> list[list[str]]:
        """The remote commands, without the start of the SSH master (share_connections)."""
        return [argv for argv in self.remote_argv() if argv != ["u@10.0.0.1"]]

    def test_known_hosts_makes_ssh_check_the_host_keys(self) -> None:
        for known_hosts, expected in (
            (None, "StrictHostKeyChecking=no"),
            ("/k/known_hosts", "StrictHostKeyChecking=yes"),
        ):
            with self.subTest(known_hosts=known_hosts), open_platform(self.options(known_hosts), READ) as api:
                ReadTools(ToolContext(api, READ, None)).node_file("w1", "/etc/hosts")
                argv = self.ssh_argv()[-1]
                self.assertIn(expected, argv)
                if known_hosts:
                    self.assertIn(f"UserKnownHostsFile={known_hosts}", argv)
                    self.assertNotIn("UserKnownHostsFile=/dev/null", argv)

    def test_a_write_in_the_profile_read_is_refused(self) -> None:
        with open_platform(self.options(), READ) as api:
            self.api.calls.clear()
            for write in (lambda: api.k8s.cordon("w1"), lambda: api.k8s.delete("v1", "Pod", "x", "ns")):
                with self.assertRaises(Refused):
                    write()
        self.assertEqual([m for m, _ in self.api_calls() if m != "GET"], [])

    def test_a_secret_is_refused_before_any_request(self) -> None:
        with open_platform(self.options(), READ) as api:
            self.api.calls.clear()
            with self.assertRaises(Refused):
                api.k8s.get("v1", "Secret", "x", "ns")
            with self.assertRaises(Refused):
                api.k8s.list("v1", "Secret", "ns")
        self.assertEqual(self.api_calls(), [])

    def test_the_files_of_the_profile(self) -> None:
        with open_platform(self.options(), READ) as api:
            read = ReadTools(ToolContext(api, READ, None))
            for path in (
                "/etc/hosts",
                "/etc/hostname",
                "/etc/cni/net.d/10-flannel.conflist",
                "/proc/meminfo",
                "/proc/sys/net/ipv4/ip_forward",
                "/proc/sys/net/ipv4/conf/all/rp_filter",
                "/sys/class/net/eth0/mtu",
                "/sys/fs/cgroup/kubepods.slice/memory.max",
                "/var/log/syslog",
            ):
                self.assertIsNotNone(read.node_file("w1", path), path)

    def test_refused_files_send_nothing(self) -> None:
        with open_platform(self.options(), READ) as api:
            read = ReadTools(ToolContext(api, READ, None))
            with self.assertRaises(ToolError) as caught:
                read.node_file("w1", "etc/hostname")
            self.assertIsInstance(caught.exception.__cause__, InvalidValue)  # a relative path is a wrong value
            for path in (
                "/etc/../root/.ssh/id_ed25519",
                "/etc//hostname",
                "/etc/./hostname",
                "/root/.bashrc",
                "/home/u/.kube/config",
                "/etc/shadow",
                "/etc/sudoers.d/x",
                "/etc/ssh/ssh_host_ed25519_key",
                "/etc/kubernetes/admin.conf",
                "/etc/kubernetes/kubelet.conf.bak",
                "/etc/kubernetes/pki/ca.key",
                "/etc/rancher/k3s/k3s.yaml",
                "/etc/passwd",
                "/etc/cni/net.d/../../shadow",
                "/proc/mounts",
                "/etc/wireguard/wg0.conf",
                "/etc/NetworkManager/system-connections/home.nmconnection",
                "/etc/krb5.keytab",
                "/etc/ssl/private/x.pem",
                "/proc/1/environ",
                "/proc/self/root/root/.ssh/id_rsa",
                "/proc/kmsg",
                "/proc/keys",
                "/proc/kallsyms",
                "/proc/1/maps",
                "/proc/net/rpc/auth.unix.ip/channel",
                "/proc/bus/pci/00/00.0",
                "/proc/sys/fs/binfmt_misc/status",
                "/proc/sys/net/ipv4/tcp_fastopen_key",
                "/sys/class/zram-control/hot_add",
                "/sys/class/ptp/ptp0/fifo",
                "/sys/kernel/tracing/trace_pipe",
                "/sys/bus/pci/devices/0000:00:1f.6/config",
                "/etc/app/DB_PASSWORD",
            ):
                with self.assertRaises(ToolError, msg=path) as caught:
                    read.node_file("w1", path)
                self.assertIsInstance(caught.exception.__cause__, Refused)
        self.assertEqual(self.node_commands(), [])  # each path is refused before a command

    def test_a_certificate_with_a_private_key_is_not_a_file(self) -> None:
        path = "/var/lib/kubelet/pki/kubelet-client-current.pem"
        self.assertIsNone(READ.limits.path_refusal(path, "allowed_certificate_paths"))
        with open_platform(self.options(), READ) as api:
            read = ReadTools(ToolContext(api, READ, None))
            for p in (path, "/var/lib/kubelet/pki/kubelet-client-2026-01-01-00-00-00.pem"):
                with self.assertRaises(ToolError, msg=p) as caught:
                    read.node_file("w1", p)
                self.assertIsInstance(caught.exception.__cause__, Refused)
        self.assertEqual(self.node_commands(), [])

    def test_node_certificates_reads_the_real_path_of_the_kubelet_client_certificate(self) -> None:
        with open_platform(self.options(), READ) as api:
            ReadTools(ToolContext(api, READ, None)).node_certificates("w1")
        path = "/var/lib/kubelet/pki/kubelet-client-current.pem"
        # openssl reads the real path (the file of the link) that the limit checks, not the link.
        self.assertIn(SUDO + ["realpath", "-e", "--", path], self.node_commands())
        openssl = SUDO + ["openssl", "x509", "-noout", "-subject", "-issuer", "-enddate", "-in", LINKS[path]]
        self.assertIn(openssl, self.node_commands())
        self.assertFalse([c for c in self.node_commands() if "kubelet-client-*.pem" in c])

    def test_a_symlink_to_a_pci_device_is_refused_after_realpath(self) -> None:
        with open_platform(self.options(), READ) as api:
            with self.assertRaisesRegex(ToolError, "is /sys/devices/pci0000:00/0000:00:1f.6/config"):
                ReadTools(ToolContext(api, READ, None)).node_file("w1", "/sys/class/net/eth0/device/config")
        self.assertEqual(self.node_commands(), [["realpath", "-e", "--", "/sys/class/net/eth0/device/config"]])

    def test_a_physical_interface_and_systemd_resolv_conf_are_read(self) -> None:
        with open_platform(self.options(), READ) as api:
            read = ReadTools(ToolContext(api, READ, None))
            for path, real in (
                ("/sys/class/net/eth0/mtu", "/sys/devices/pci0000:00/0000:00:1f.6/net/eth0/mtu"),
                ("/etc/resolv.conf", "/run/systemd/resolve/stub-resolv.conf"),
            ):
                read.node_file("w1", path)
                self.assertIn(["realpath", "-e", "--", path], self.node_commands())
                self.assertIn(READ_FILE + [real], self.node_commands())

    def test_a_blocking_file_ends_at_the_timeout(self) -> None:
        fast = dataclasses.replace(READ, limits=dataclasses.replace(READ.limits, max_seconds=1))
        with open_platform(self.options(), fast) as api:
            with self.assertRaisesRegex(ToolError, r"timeout -k 2 (?:0\.\d{3}|1\.000) head -c 65537 -- /var/log/fifo"):
                ReadTools(ToolContext(api, fast, None)).node_file("w1", "/var/log/fifo")


def log(*texts: str, start: int = 0) -> Items[LogLine]:
    """Log lines one second apart from T0 + start seconds."""
    return Items([LogLine(T0 + datetime.timedelta(seconds=start + i), t) for i, t in enumerate(texts)])


def stamped(second: int, text: str) -> str:
    return f"2026-12-20T10:00:{second:02d}.000000Z {text}"


class LogSearchTest(unittest.TestCase):
    """k8s_logs and node_container_logs: since, until, match and context (log_query and log_answer)."""

    calls: dict[str, Any] = {}  # the arguments of the last log_lines call

    def search(self, lines: Items[LogLine], **kwargs: Any) -> dict[str, Any]:
        api = no_nodes()
        api.k8s.log_lines.return_value = lines
        out = ReadTools(ToolContext(api, READ, None)).k8s_logs("ns", "p", **kwargs)
        assert out is not None
        self.calls = api.k8s.log_lines.call_args.kwargs
        return out

    def test_without_until_and_match_the_source_gets_tail_and_log_bytes(self) -> None:
        out = self.search(log("a", "b", "c"), tail=2, since="2026-12-20T10:00:00.5Z")
        self.assertEqual(out, {"tail": 2, "truncated": False, "text": stamped(1, "b") + "\n" + stamped(2, "c")})
        self.assertEqual((self.calls["tail"], self.calls["max_bytes"]), (2, READ.bounds.log_bytes))
        self.assertEqual(self.calls["since"], datetime.datetime(2026, 12, 20, 10, 0, 0, 500000, tzinfo=datetime.UTC))
        self.assertEqual(self.search(log("a", "b"), since="2026-12-20T10:00:00.5Z")["text"], stamped(1, "b"))

    def test_with_until_or_match_the_tool_scans(self) -> None:
        self.search(log("a"), until="2026-12-20T10:00:05Z")
        self.assertEqual((self.calls["tail"], self.calls["max_bytes"]), (None, READ.bounds.log_scan_bytes))
        self.search(log("a"), match="a")
        self.assertEqual((self.calls["tail"], self.calls["max_bytes"]), (None, 16_777_216))

    def test_until_selects_lines_out_of_order(self) -> None:
        lines = log("a", "b", "c", "d")
        late = Items([lines[0], lines[3], lines[1], lines[2]])  # d is after until, and b and c come after d
        out = self.search(late, until="2026-12-20T10:00:02+00:00")
        self.assertEqual(out["text"].splitlines(), [stamped(0, "a"), stamped(1, "b"), stamped(2, "c")])  # not a stop
        utc_plus_one = self.search(lines, since="2026-12-20T11:00:01+01:00", until="2026-12-20T11:00:02+01:00")
        self.assertEqual(utc_plus_one["text"].splitlines(), [stamped(1, "b"), stamped(2, "c")])

    def test_match_keeps_the_newest_tail_matches(self) -> None:
        out = self.search(log("x 1", "y", "x 2", "x 3"), match="x", tail=2)
        self.assertEqual(out["text"].splitlines(), [stamped(2, "x 2"), stamped(3, "x 3")])
        self.assertEqual(self.search(log("X"), match="x")["text"], "")  # case-sensitive

    def test_context_groups_merge_and_have_separators(self) -> None:
        texts = ["0", "1", "hit 2", "3", "4", "hit 5", "6", "7", "8", "9", "10", "hit 11", "12"]
        out = self.search(log(*texts), match="hit", context=1)
        self.assertEqual(
            out["text"].splitlines(),
            [stamped(i, texts[i]) for i in (1, 2, 3)]  # touches the next group: 3 and 4 are next to each other
            + [stamped(i, texts[i]) for i in (4, 5, 6)]
            + ["--"]
            + [stamped(i, texts[i]) for i in (10, 11, 12)],
        )
        overlap = self.search(log("hit 0", "1", "hit 2", "3"), match="hit", context=2)["text"].splitlines()
        self.assertEqual(overlap, [stamped(i, t) for i, t in enumerate(["hit 0", "1", "hit 2", "3"])])  # no marker
        zero = self.search(log("hit 0", "1", "hit 2"), match="hit", context=0)["text"].splitlines()
        self.assertEqual(zero, [stamped(0, "hit 0"), "--", stamped(2, "hit 2")])

    def test_truncated_by_the_scan_or_by_log_bytes(self) -> None:
        scan = Items(log("hit"), truncated=True)
        self.assertTrue(self.search(scan, match="hit")["truncated"])
        big = log(*[f"hit {i} " + "x" * 10_000 for i in range(300)])
        out = self.search(big, match="hit", tail=200)
        self.assertTrue(out["truncated"])  # 200 matches of 10 KB: more than log_bytes
        self.assertLessEqual(len(out["text"].encode()), READ.bounds.log_bytes)
        self.assertIn(" hit 100 ", out["text"].splitlines()[0])  # the newest 200 matches, from their start

    def test_the_hint_of_a_cut_scan(self) -> None:
        p = Pager(READ.bounds)
        reply = p.reply("k8s_logs", {"tail": 200, "truncated": True, "text": "x" * 100 + "\n" + "y" * 30000})
        self.assertIn("the scan stopped before the end of the log: give a later since", reply.text)


class ServerTest(unittest.TestCase):
    def test_ci_log_without_color_codes_and_only_the_tail(self) -> None:
        ci = mock.Mock()
        ci.build_log_lines.return_value = iter_lines(["\x1b[32mfetching\x1b[0m\r", "one\r", "two\r"])
        out = ReadTools(ToolContext(mock.Mock(), READ, ci)).ci_build_log(
            "deploy", "rollout", build_number=3, attempt=1, tail=2
        )
        self.assertEqual(out, {"tail": 2, "truncated": False, "text": "one\ntwo"})
        ci.build_log_lines.assert_called_once_with(
            "deploy", "rollout", build=3, attempt=1, max_bytes=READ.bounds.ci_log_bytes
        )
        ci.build_log_lines.return_value = None
        self.assertIsNone(
            ReadTools(ToolContext(mock.Mock(), READ, ci)).ci_build_log("deploy", "rollout", build_number=9)
        )

    def test_ci_log_from_a_line_stops_reading(self) -> None:
        ci = mock.Mock()
        read: list[int] = []
        lines = Lines(counted(1000, read))
        ci.build_log_lines.return_value = lines
        out = ReadTools(ToolContext(mock.Mock(), READ, ci)).ci_build_log("p", "j", build_number=1, start=10, tail=3)
        assert out is not None
        self.assertEqual(out["text"], "line 10\nline 11\nline 12")
        self.assertEqual(len(read), 12)  # the other lines are not read
        self.assertTrue(lines.closed)

    def test_ci_log_truncated_comes_from_ktest_api(self) -> None:
        ci = mock.Mock()
        ci.build_log_lines.return_value = iter_lines(["a", "b"], truncated=True)
        out = ReadTools(ToolContext(mock.Mock(), READ, ci)).ci_build_log("p", "j", build_number=1)
        self.assertTrue(out is not None and out["truncated"])
        ci.build_log_lines.return_value = iter_lines([f"line {i}" for i in range(500)])
        out = ReadTools(ToolContext(mock.Mock(), READ, ci)).ci_build_log("p", "j", build_number=1, tail=10**9)
        assert out is not None
        self.assertEqual(len(out["text"].splitlines()), READ.bounds.log_lines)  # the bound of the profile

    def test_ci_log_bytes_keep_the_start_of_the_lines(self) -> None:
        ci = mock.Mock()
        small = dataclasses.replace(READ, bounds=dataclasses.replace(READ.bounds, log_bytes=10))
        ci.build_log_lines.return_value = iter_lines(["éééé", "bbbb", "cccc"])
        out = ReadTools(ToolContext(mock.Mock(), small, ci)).ci_build_log("p", "j", build_number=1)
        self.assertEqual(out, {"tail": 200, "truncated": True, "text": "éééé\nb"})
        ci.build_log_lines.return_value = iter_lines(["ééééé", "b"])
        out = ReadTools(ToolContext(mock.Mock(), small, ci)).ci_build_log("p", "j", build_number=1)
        self.assertEqual(out, {"tail": 200, "truncated": True, "text": "ééééé"})  # 10 bytes: no part of a character

    def test_ci_builds_newest_first(self) -> None:
        ci = mock.Mock()
        ci.builds.return_value = Items([Build(12, "12", "failed", 100, 160, "main", "deploy", "unit")])
        out = ReadTools(ToolContext(mock.Mock(), READ, ci)).ci_builds("deploy", "unit", limit=10**9)
        self.assertEqual(
            out,
            {"truncated": False,
             "items": [{"id": 12, "name": "12", "status": "failed", "start_time": 100, "end_time": 160}
                       | {"team": "main", "pipeline": "deploy", "job": "unit"}]},
        )  # fmt: skip
        self.assertEqual(ci.builds.call_args, mock.call("deploy", "unit", limit=READ.bounds.list_items))
        ci.builds.return_value = None
        self.assertIsNone(ReadTools(ToolContext(mock.Mock(), READ, ci)).ci_builds("deploy", "nosuch"))
        with self.assertRaisesRegex(ToolError, "the server has no Concourse"):
            ReadTools(ToolContext(mock.Mock(), READ, None)).ci_builds("deploy", "unit")

    def test_ci_log_lines_that_match(self) -> None:
        ci = mock.Mock()
        ci.build_log_lines.return_value = iter_lines(["ok", "error: disk full", "ok", "error: timeout"])
        out = ReadTools(ToolContext(mock.Mock(), READ, ci)).ci_build_log(
            "p", "j", build_number=1, match="error", tail=1
        )
        self.assertEqual(out, {"tail": 1, "truncated": False, "text": "4: error: timeout"})  # tail counts the matches

    def test_event_and_node_rows(self) -> None:
        event = {
            "metadata": {"name": "p.1"},  # each Kubernetes event has a name
            "type": "Warning",
            "reason": "BackOff",
            "message": "restarting",
            "lastTimestamp": "t1",
            "involvedObject": {"kind": "Pod", "namespace": "ns", "name": "p"},
        }
        self.assertEqual(event_row(Event.from_raw(event), READ.filters)["object"], "Pod/ns/p")
        self.assertEqual(event_row(Event.from_raw(event), READ.filters)["count"], 1)
        node: dict[str, Any] = {
            "metadata": {"name": "n1"},
            "spec": {"unschedulable": True},
            "status": {"conditions": [{"type": "Ready", "status": "True"}]},
        }
        row = node_row(K8sNode.from_raw(node), READ.filters)
        self.assertEqual((row["unschedulable"], row["conditions"][0]["status"], row["taints"]), (True, "True", []))
        full = {
            "metadata": {"name": "n1"},
            "spec": {"taints": [{"key": "k", "effect": "NoSchedule"}]},
            "status": {
                "conditions": [
                    {"type": "Ready", "status": "True", "reason": "KubeletReady", "lastTransitionTime": "t2"}
                ],
                "nodeInfo": {"osImage": "Debian 13", "kubeletVersion": "v1.34.1"},
            },
        }
        row = node_row(K8sNode.from_raw(full), READ.filters)
        self.assertNotIn("raw", row)
        self.assertEqual(node_row(K8sNode.from_raw(full, raw=True), READ.filters)["raw"], full)
        self.assertEqual(row["taints"], [{"key": "k", "value": "", "effect": "NoSchedule"}])
        self.assertEqual(
            row["conditions"][0],
            {"type": "Ready", "status": "True", "reason": "KubeletReady", "last_transition_time": "t2"},
        )
        self.assertEqual((row["os"], row["kubelet"]), ("Debian 13", "v1.34.1"))

    def test_ktest_error_goes_to_the_agent(self) -> None:
        with self.assertRaisesRegex(ToolError, "no permission"):
            ask(fail)

    def test_proc_files_of_a_wrong_form_go_to_the_agent(self) -> None:
        good_meminfo, good_loadavg = "MemTotal:  2048 kB\n", "0.1 0.2 0.3 1/2 3\n"
        for meminfo, loadavg, why in (
            ("MemTotal: lots\n", good_loadavg, "/proc/meminfo: a line of a wrong form"),
            ("no colon\n", good_loadavg, "/proc/meminfo: a line of a wrong form"),
            (good_meminfo, "0.1 0.2\n", "/proc/loadavg: a wrong form"),
        ):
            api = mock.Mock()
            api.node.return_value.name = "w1"
            texts = {"/proc/meminfo": meminfo, "/proc/loadavg": loadavg}
            file = api.node.return_value.file
            file.side_effect = lambda path, t=texts, **_: FileContent(path, t.get(path, ""), False)
            with self.subTest(meminfo=meminfo, loadavg=loadavg):
                with self.assertRaisesRegex(ToolError, why) as caught:
                    ReadTools(ToolContext(api, READ, None)).node_resources("w1")
                self.assertIsInstance(caught.exception.__cause__, JSONError)

    def test_a_wrong_node_name_goes_to_the_agent(self) -> None:
        api = mock.Mock()
        api.node.return_value = None
        api.nodes = []
        with self.assertRaisesRegex(ToolError, "no node 'x'"):
            ReadTools(ToolContext(api, READ, None)).node_file("x", "/etc/hosts")


class RefusalTest(unittest.TestCase):
    def test_journal_match_is_literal(self) -> None:
        api = mock.Mock()
        api.node.return_value.journal.entries.return_value = Journal()
        ReadTools(ToolContext(api, READ, None)).node_journal("n1", match="a.b (c)")
        self.assertEqual(api.node.return_value.journal.entries.call_args.kwargs["match"], r"a\.b\ \(c\)")

    def test_tail_is_tail_in_node_journal_and_node_kernel_problems(self) -> None:
        api = mock.Mock()
        journal = api.node.return_value.journal
        journal.entries.return_value = Journal()
        journal.kernel_problems.return_value = Journal()
        ReadTools(ToolContext(api, READ, None)).node_journal("n1", tail=3)
        ReadTools(ToolContext(api, READ, None)).node_kernel_problems("n1", tail=4)
        self.assertEqual(journal.entries.call_args.kwargs["tail"], 3)
        self.assertNotIn("keep", journal.entries.call_args.kwargs)
        self.assertEqual(journal.kernel_problems.call_args.kwargs, {"boot": 0, "tail": 4})

    def test_the_journal_tools_give_null_for_a_boot_that_is_not_in_the_journal(self) -> None:
        api = mock.Mock()
        journal = api.node.return_value.journal
        journal.entries.return_value = None
        journal.kernel_problems.return_value = None
        tools = ReadTools(ToolContext(api, READ, None))
        self.assertIsNone(tools.node_journal("n1", boot=-9))
        self.assertIsNone(tools.node_kernel_problems("n1", boot=-9))

    def test_no_secrets_from_kubernetes(self) -> None:
        api = mock.Mock()
        for kind in ("Secret", "secret", "v1/Secret"):
            with self.assertRaisesRegex(ToolError, "the tools do not read the kind"):
                ReadTools(ToolContext(api, READ, None)).k8s_get(kind, "x", "ns")  # ty: ignore[invalid-argument-type]
            with self.assertRaisesRegex(ToolError, "the tools do not read the kind"):
                ReadTools(ToolContext(api, READ, None)).k8s_list(kind)  # ty: ignore[invalid-argument-type]
            with self.assertRaisesRegex(ToolError, "the tools do not read the kind"):
                api_version(kind)
        api.k8s.get.assert_not_called()
        api.k8s.list.assert_not_called()

    def test_limits_of_the_tools(self) -> None:
        tools = ReadTools(ToolContext(mock.Mock(), READ, mock.Mock()))
        wrong: list[tuple[str, dict[str, Any]]] = [
            ("node_journal", {"node": "n1", "match": "x" * 201}),
            ("node_journal", {"node": "n1", "match": ""}),
            ("k8s_logs", {"namespace": "ns", "pod": "p", "match": "x" * 201}),
            ("node_container_logs", {"node": "n1", "container": "c1", "match": "x" * 201}),
            ("ci_build_log", {"pipeline": "p", "job": "j", "build_number": 1, "match": "x" * 201}),
            ("k8s_logs", {"namespace": "ns", "pod": "p", "context": 2}),  # context needs match
            ("k8s_logs", {"namespace": "ns", "pod": "p", "match": "x", "context": 6}),
            ("k8s_logs", {"namespace": "ns", "pod": "p", "match": "x", "context": -1}),
            ("k8s_logs", {"namespace": "ns", "pod": "p", "since": "2026-12-20 10:00:00"}),  # no zone
            ("node_container_logs", {"node": "n1", "container": "c1", "until": "yesterday"}),
            ("node_journal", {"node": "n1", "tail": 0}),
            ("node_kernel_problems", {"node": "n1", "tail": -1}),
            ("k8s_logs", {"namespace": "ns", "pod": "p", "tail": 0}),
            ("node_container_logs", {"node": "n1", "container": "c1", "tail": 0}),
            ("ci_build_log", {"pipeline": "p", "job": "j", "build_number": 1, "tail": 0}),
            ("k8s_list", {"kind": "Pod", "limit": 0}),
            ("k8s_pods", {"limit": 0}),
            ("k8s_nodes", {"limit": 0}),
            ("k8s_events", {"limit": 0}),
        ]
        for name, kwargs in wrong:
            with self.assertRaises(ToolError, msg=f"{name} {kwargs}"):
                getattr(tools, name)(**kwargs)


class RateLimitTest(unittest.TestCase):
    def test_a_sliding_window_for_each_tool(self) -> None:
        limit = RateLimit(2)
        limit.count("nodes", 0.0)
        limit.count("nodes", 10.0)
        limit.count("k8s_nodes", 10.0)  # another tool has its own window
        with self.assertRaisesRegex(ToolError, "rate limit: 2 calls per minute"):
            limit.count("nodes", 59.0)
        limit.count("nodes", 60.0)  # the call at 0.0 is out of the window
        with self.assertRaisesRegex(ToolError, "rate limit"):
            limit.count("nodes", 69.0)

    def test_the_server_refuses_a_call_over_the_limit(self) -> None:
        with self.assertLogs("ktest_mcp"):
            server = build("read", dataclasses.replace(READ, rate_limit=1), no_nodes())
        with self.assertLogs("ktest_mcp"):
            call(server, "nodes", {})
        with self.assertLogs("ktest_mcp") as logs, self.assertRaisesRegex(ToolError, "rate limit: 1 calls per minute"):
            call(server, "nodes", {})
        self.assertIn('call "nodes" {} unknown=0 profile=read error size=0', logs.output[-1])

    def test_an_unknown_tool_name_adds_no_window(self) -> None:
        with self.assertLogs("ktest_mcp"):
            server = build("read", dataclasses.replace(READ, rate_limit=1), no_nodes())
        for i in range(50):
            with self.assertLogs("ktest_mcp"), self.assertRaises(ToolError):
                call(server, f"nosuch{i}", {})
        assert isinstance(server, AuditedServer) and server.rate_limit is not None
        self.assertEqual(server.rate_limit.calls, {})

    def test_each_profile_has_a_rate_limit(self) -> None:
        for name, profile in PROFILES.items():
            with self.subTest(profile=name), self.assertLogs("ktest_mcp"):
                self.assertEqual(profile.rate_limit, 60)
                server = build(name, profile, no_nodes())
                for _ in range(60):
                    call(server, "nodes", {})
                with self.assertRaisesRegex(ToolError, "rate limit: 60 calls per minute"):
                    call(server, "nodes", {})


class Overlap:
    """A fake read that takes 0.2 s. It records the most reads that ran at the same time."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.running = 0
        self.most = 0

    def __call__(self, **_: object) -> list[Any]:
        with self.lock:
            self.running += 1
            self.most = max(self.most, self.running)
        time.sleep(0.2)
        with self.lock:
            self.running -= 1
        return []


async def two_calls(server: MCPServer, first: str, second: str) -> None:
    await asyncio.gather(
        server.call_tool("node_journal_boots", {"node": first}),
        server.call_tool("node_journal_boots", {"node": second}),
    )


class NodeLockTest(unittest.TestCase):
    def test_one_call_at_a_time_for_each_node(self) -> None:
        for first, second, most in (("w1", "w1", 1), ("w1", "10.0.0.1", 1), ("w1", "w2", 2)):
            api = no_nodes()
            overlap = Overlap()
            w1, w2 = mock.Mock(), mock.Mock()
            w1.name, w2.name = "w1", "w2"
            w1.journal.boots.side_effect = w2.journal.boots.side_effect = overlap
            api.node.side_effect = {"w1": w1, "10.0.0.1": w1, "w2": w2}.get
            with self.assertLogs("ktest_mcp"):
                server = build("read", PROFILES["read"], api)
                asyncio.run(two_calls(server, first, second))
            self.assertEqual(overlap.most, most, (first, second))

    def test_no_lock_for_a_name_that_is_not_a_node(self) -> None:
        api = no_nodes()
        api.node.return_value = None
        with self.assertLogs("ktest_mcp"):
            server = build("read", PROFILES["read"], api)
        assert isinstance(server, AuditedServer)
        for name in ("x", "y" * 100, "z"):
            with self.assertLogs("ktest_mcp"), self.assertRaisesRegex(ToolError, "no node"):
                call(server, "node_journal_boots", {"node": name})
        self.assertEqual(server.node_locks.locks, {})
        self.assertIsInstance(server.node_locks, NodeLocks)


class ProbeLockTest(unittest.TestCase):
    def test_a_probe_locks_the_nodes_of_both_pods_sorted(self) -> None:
        api = mock.Mock()
        pods = {
            "a": {
                "metadata": {"name": "a", "namespace": "ns"},
                "spec": {"nodeName": "w2"},
                "status": {"podIPs": [{"ip": "10.0.0.2"}]},
            },
            "b": {
                "metadata": {"name": "b", "namespace": "ns"},
                "spec": {"nodeName": "w1"},
                "status": {"podIPs": [{"ip": "10.0.0.1"}]},
            },
        }
        api.k8s.get.side_effect = lambda _v, _k, name, _ns: pods.get(name)
        nodes = {"w1": mock.Mock(), "w2": mock.Mock()}
        nodes["w1"].name, nodes["w2"].name = "w1", "w2"
        api.node.side_effect = nodes.get
        args = {"from_namespace": "ns", "from_pod": "a", "to_namespace": "ns", "to_pod": "b"}
        self.assertEqual(probe_nodes(api, "pod_path", args), ["w1", "w2"])
        with self.assertLogs("ktest_mcp"):
            server = build("diagnose", DIAGNOSE, api)
        assert isinstance(server, AuditedServer)
        self.assertEqual(asyncio.run(server.lock_names("pod_path", args)), ["w1", "w2"])
        self.assertEqual(probe_nodes(api, "pod_probe", dict(args, to_pod="a")), ["w2"])
        self.assertEqual(probe_nodes(api, "pod_probe", dict(args, to_pod=3)), [])
        dns = {"namespace": "ns", "pod": "a", "name": "kubernetes.default"}
        self.assertEqual(asyncio.run(server.lock_names("pod_dns", dns)), ["w2"])
        self.assertEqual(probe_nodes(api, "pod_dns", dict(dns, pod=None)), [])
        with self.assertRaisesRegex(ToolError, "no pod ns/c"):
            probe_nodes(api, "pod_probe", dict(args, to_pod="c"))


class LimitTest(unittest.TestCase):
    def test_the_tools_pass_the_value_of_the_agent_or_the_bound(self) -> None:
        api = no_nodes()
        api.k8s.nodes.return_value = Items([K8sNode.from_raw({"metadata": {"name": n}}) for n in ("a", "b")], True)
        api.k8s.pods.return_value = api.k8s.events.return_value = Items()
        read = ReadTools(ToolContext(api, READ, None))
        found = read.k8s_nodes(limit=2)
        self.assertEqual((found["truncated"], [n["name"] for n in found["items"]]), (True, ["a", "b"]))
        self.assertEqual(read.k8s_pods(limit=5), {"truncated": False, "items": []})
        self.assertEqual(read.k8s_events(), {"truncated": False, "items": []})
        api.k8s.nodes.assert_called_once_with(limit=2, raw=False)
        api.k8s.pods.assert_called_once_with(namespace=None, label_selector=None, node=None, limit=5, raw=False)
        api.k8s.events.assert_called_once_with(
            namespace=None, object_name=None, warnings_only=False, limit=READ.bounds.list_items, raw=False
        )

    def test_iptables_chains_and_the_rules_of_a_chain(self) -> None:
        api = no_nodes()
        api.node.return_value.netns.iptables.return_value = {"INPUT": ["-A INPUT -j a", "-A INPUT -j b"], "FWD": []}
        read = ReadTools(ToolContext(api, READ, None))
        self.assertEqual(
            read.node_iptables_chains("n1"),
            {"table": "filter", "items": [{"chain": "INPUT", "rule_count": 2}, {"chain": "FWD", "rule_count": 0}]},
        )
        self.assertEqual(
            read.node_iptables("n1", "INPUT"),
            {"table": "filter", "chain": "INPUT", "items": ["-A INPUT -j a", "-A INPUT -j b"]},
        )
        self.assertIsNone(read.node_iptables("n1", "NOSUCH"))  # "not there" is null

    def test_node_containers_narrows_by_pod_and_name(self) -> None:
        api = no_nodes()
        rows = [
            Container("c1", "app", "s1", "p1", "ns", "u1", "img", "ref", "running", 1.0, 0, {}, {}),
            Container("c2", "side", "s1", "p1", "ns", "u1", "img", "ref", "running", 2.0, 0, {}, {}),
            Container("c3", "app", "s2", "p2", "ns", "u2", "img", "ref", "exited", 3.0, 1, {}, {}),
        ]
        api.node.return_value.cri.containers.return_value = rows
        read = ReadTools(ToolContext(api, READ, None))
        self.assertEqual([c["id"] for c in read.node_containers("n1", pod="p1")["items"]], ["c1", "c2"])
        self.assertEqual([c["id"] for c in read.node_containers("n1", name="app")["items"]], ["c1", "c3"])
        self.assertEqual([c["id"] for c in read.node_containers("n1", pod="p2", name="app")["items"]], ["c3"])
        self.assertEqual(read.node_containers("n1", pod="nosuch"), {"items": []})
        api.node.return_value.cri.containers.assert_called_with(state=None)

    def test_truncated_comes_from_ktest_api(self) -> None:
        api = no_nodes()
        api.k8s.list.return_value = Items([{"kind": "Pod"}], truncated=True)
        self.assertTrue(ReadTools(ToolContext(api, READ, None)).k8s_list("Pod", "ns")["truncated"])
        api.k8s.log_lines.return_value = Items([LogLine(T0, "abc")], truncated=True)
        self.assertEqual(
            ReadTools(ToolContext(api, READ, None)).k8s_logs("ns", "p"),
            {"tail": 200, "truncated": True, "text": "2026-12-20T10:00:00.000000Z abc"},
        )
        api.k8s.log_lines.return_value = None
        self.assertIsNone(ReadTools(ToolContext(api, READ, None)).k8s_logs("ns", "p"))


class SiteToolTest(SiteTestCase):
    """The tools against the fake site: the exact commands, node_file, and the audit line."""

    def tools(self) -> ReadTools:
        ci = mock.Mock()
        ci.build_log_lines.side_effect = no_lines
        ci.builds.return_value = Items([])
        return ReadTools(ToolContext(self.t, READ, ci))

    def test_each_read_tool_sends_exact_commands(self) -> None:
        read = self.tools()
        for name in sorted(READ_NAMES):
            with self.subTest(tool=name):
                self.log.write_text("")
                self.api.calls.clear()
                getattr(read, name)(**BASE_ARGS[name])
                self.assertEqual(self.remote_argv(), COMMANDS[name])
                calls = [c for c in self.api_calls() if not discovery(c[1])]
                self.assertEqual(calls, API_CALLS.get(name, []))

    def test_each_tool_gives_json_through_the_server(self) -> None:
        ci = mock.Mock()
        ci.build_log_lines.side_effect = lambda *_, **__: iter_lines(["a", "b"])
        ci.builds.return_value = Items([])
        with self.assertLogs("ktest_mcp"):
            server = build("diagnose", DIAGNOSE, self.t, ci)
        for name in sorted(READ_NAMES | PROBE_NAMES):
            with self.subTest(tool=name), self.assertLogs("ktest_mcp"):
                result = call(server, name, BASE_ARGS[name])
                self.assertFalse(result.is_error)
                for item in result.content:
                    json.loads(item.text)
        with self.assertLogs("ktest_mcp"):
            interfaces = answer(server, "node_interfaces", {"node": "w1"})
        self.assertEqual([i["name"] for i in interfaces["items"]], ["eth0"])
        self.assertNotIn("netns", interfaces["items"][0])

    def test_each_tool_keeps_the_result_contract(self) -> None:
        ci = mock.Mock()
        ci.build_log_lines.side_effect = lambda *_, **__: iter_lines(["a", "b"])
        ci.builds.return_value = Items([])
        with self.assertLogs("ktest_mcp"):
            server = build("diagnose", DIAGNOSE, self.t, ci)
        for name in sorted(READ_NAMES | PROBE_NAMES):
            with self.subTest(tool=name), self.assertLogs("ktest_mcp"):
                self.assertEqual(contract_errors(answer(server, name, BASE_ARGS[name])), [])
        with self.assertLogs("ktest_mcp"):
            for name, args in (
                ("node_file", {"node": "w1", "path": "/var/log/missing"}),
                ("node_iptables", {"node": "w1", "chain": "NOSUCH"}),
                ("node_nftables", {"node": "w1", "family": "ip", "table": "filter", "chain": "NOSUCH"}),
                ("node_link_stats", {"node": "w1", "interface": "nosuch0"}),
                ("k8s_kubelet_config", {"node": "nosuch"}),
            ):
                self.assertIsNone(answer(server, name, args), name)  # "not there" is null

    def test_the_contract_check_finds_each_break(self) -> None:
        self.assertEqual(contract_errors({"a": [1], "b": {"c": 1}}), [])  # a small object
        self.assertEqual(contract_errors({"tail": 3, "truncated": True, "text": "x"}), [])
        for bad in (
            [1],
            {"items": [], "text": ""},
            {"items": "x"},
            {"rows": [1], "items": []},
            {"page": 1, "items": []},
        ):
            self.assertNotEqual(contract_errors(bad), [], bad)

    def test_include_raw_adds_what_the_source_sent(self) -> None:
        with self.assertLogs("ktest_mcp"):
            server = build("read", PROFILES["read"], self.t)
        tools = listed(server)
        with_flag = sorted(n for n, t in tools.items() if "include_raw" in t.input_schema.get("properties", {}))
        self.assertEqual(with_flag, sorted(RAW_TOOLS))
        for name in with_flag:
            with self.subTest(tool=name), self.assertLogs("ktest_mcp"):
                answer(server, name, dict(BASE_ARGS[name], include_raw=True))
        with self.assertLogs("ktest_mcp"):
            plain_rows = answer(server, "node_interfaces", {"node": "w1"})["items"]
            pods = answer(server, "k8s_pods", {"namespace": "env", "include_raw": True})
            nodes = answer(server, "k8s_nodes", {"include_raw": True})
        self.assertNotIn("raw", plain_rows[0])
        env = pods["items"][0]["raw"]["spec"]["containers"][0]["env"][0]
        self.assertEqual(env["name"], "TOKEN")
        self.assertNotIn("secret", json.dumps(pods))  # the env value is removed as in k8s_get
        self.assertEqual(nodes["items"][0]["raw"]["metadata"]["name"], "w1")

    def test_plain_skips_back_references_and_raw(self) -> None:
        node = self.t.node("w1")
        assert node is not None
        (eth0,) = node.netns.interfaces()
        objects = [
            eth0,
            node.netns.at("eth0"),
            TcState(node.netns, "eth0", [], {"ingress": [], "egress": []}),
            Device(node=node, address="0000:3b:00.0", bus="pci", driver="mlx5_core", role="pf", numa_node=None),
            Mlx(node, "0000:3b:00.0"),
            ProbeResult(node.netns.probe("10.0.0.2")),
        ]
        for obj in objects:
            with self.subTest(cls=type(obj).__name__):
                found = plain(obj)
                json.dumps(found)
                self.assertFalse({"netns", "node", "probe", "raw"} & set(found))
        self.assertEqual(plain(eth0)["name"], "eth0")

    def test_an_unexpected_exception_tells_its_type_and_message(self) -> None:
        with self.assertLogs("ktest_mcp"):
            server = build("read", PROFILES["read"], self.t)
        with (
            mock.patch.object(ReadTools, "_node", side_effect=TypeError("cannot pickle '_thread.lock' object")),
            self.assertLogs("ktest_mcp") as logs,
            self.assertRaisesRegex(
                ToolError, r"internal error in node_interfaces: TypeError: cannot pickle '_thread.lock' object"
            ),
        ):
            call(server, "node_interfaces", {"node": "w1"})
        self.assertIn("Traceback", "\n".join(logs.output))

    def test_each_node_command_ends_on_the_node(self) -> None:
        read = self.tools()
        read.node_file("w1", "/etc/hosts")
        read.node_journal("w1")
        read.node_iptables_chains("w1")
        prefix = PATH_PREFIX + "timeout -k 2 "
        remotes = [r for r in self.raw_remotes() if r.startswith(PATH_PREFIX)]
        self.assertTrue(remotes)
        for remote in remotes:
            self.assertTrue(remote.startswith(prefix), remote)
            seconds, _, rest = remote.removeprefix(prefix).partition(" ")
            self.assertLessEqual(float(seconds), 30.0, remote)
            self.assertFalse(rest.startswith("timeout"), remote)  # one timeout, before sudo

    def test_node_journal_refuses_a_unit_glob(self) -> None:
        read = self.tools()
        for units in (["*"], ["kube*"], ["kubelet.service", "a?"], ["[a-z]*"]):
            with self.assertRaisesRegex(ToolError, "glob", msg=str(units)):
                read.node_journal("w1", units=units)
        self.assertEqual(self.remote_argv(), [])

    def test_node_sysctls_obeys_the_file_paths(self) -> None:
        read = self.tools()
        self.assertEqual(read.node_sysctls("w1", ["net.ipv4.ip_forward"])["items"][0]["value"], "1")
        sent = len(self.remote_argv())
        for name in ("fs.binfmt_misc.status", "fs/binfmt_misc/register", "net.ipv4.tcp_fastopen_key", "user.x"):
            with self.assertRaises(ToolError, msg=name) as caught:
                read.node_sysctls("w1", ["net.ipv4.ip_forward", name])
            self.assertIsInstance(caught.exception.__cause__, Refused)
        self.assertEqual(len(self.remote_argv()), sent)

    def test_a_nul_character_is_refused(self) -> None:
        read = self.tools()
        with self.assertRaisesRegex(ToolError, "NUL"):
            read.node_journal("w1", match="a\x00b")
        with self.assertRaisesRegex(ToolError, "NUL"):
            read.node_file("w1", "/etc/hosts\x00x")
        self.assertEqual(self.remote_argv(), [])

    def test_node_file_reads_without_sudo(self) -> None:
        read = self.tools()
        self.assertEqual(
            read.node_file("w1", "/etc/hosts"),
            {"truncated": False, "text": "the text of /etc/hosts"},
        )
        self.assertIsNone(read.node_file("w1", "/var/log/missing"))
        big = read.node_file("w1", "/var/log/big")
        assert big is not None
        self.assertEqual((big["truncated"], len(big["text"])), (True, 65536))
        with self.assertRaisesRegex(ToolError, "w1: .*/var/log/root-only.*Permission denied"):
            read.node_file("w1", "/var/log/root-only")
        self.assertTrue(all(argv[0] in ("realpath", "head") for argv in self.remote_argv()))

    def test_k8s_get_removes_the_values(self) -> None:
        read = self.tools()
        found = read.k8s_get("ConfigMap", "cm", "ns")
        assert found is not None
        self.assertEqual(found["data"], {"keys": ["mode", "password"]})
        self.assertNotIn("kubectl.kubernetes.io/last-applied-configuration", found["metadata"]["annotations"])

    def test_each_call_writes_an_audit_line(self) -> None:
        with self.assertLogs("ktest_mcp"):
            server = build("read", PROFILES["read"], self.t)
        with self.assertLogs("ktest_mcp") as logs:
            call(server, "node_file", {"node": "w1", "path": "/etc/hosts"})
        self.assertRegex(
            logs.output[-1],
            r'call "node_file" \{"node": "w1", "path": "/etc/hosts"\} unknown=0 profile=read ok size=\d+',
        )

    def test_a_newline_in_the_tool_name_cannot_forge_a_line(self) -> None:
        with self.assertLogs("ktest_mcp"):
            server = build("read", PROFILES["read"], self.t)
        forged = 'nodes {} unknown=0 profile=read ok size=1\ncall node_run {"cmd": "id"}'
        with self.assertLogs("ktest_mcp") as logs, self.assertRaises(ToolError):
            call(server, forged, {})
        self.assertEqual(len(logs.records), 1)
        self.assertNotIn("\n", logs.records[-1].getMessage())
        self.assertTrue(logs.records[-1].getMessage().startswith('call "nodes {} unknown=0'))

    def test_a_long_value_cannot_hide_the_other_arguments(self) -> None:
        with self.assertLogs("ktest_mcp"):
            server = build("read", PROFILES["read"], self.t)
        with self.assertLogs("ktest_mcp") as logs:
            call(server, "node_file", {"path": "/var/log/" + "x" * 300, "node": "w1"})
        line = logs.output[-1]
        self.assertIn('"node": "w1"', line)  # each value is cut, not the whole line
        self.assertIn("profile=read ok", line)
        self.assertLess(len(line), 300)
        self.assertNotIn("x" * (AUDIT_VALUE + 1), line)

    def test_an_unknown_argument_is_refused_before_the_call(self) -> None:
        with self.assertLogs("ktest_mcp"):
            server = build("read", PROFILES["read"], self.t)
        with self.assertLogs("ktest_mcp") as logs, self.assertRaisesRegex(ToolError, "1 arguments"):
            call(server, "node_file", {"node": "w1", "path": "/etc/hosts", "pad": "y" * 5000})
        self.assertIn('unknown=1 ["pad"] profile=read error', logs.output[-1])  # the name, never the value
        self.assertNotIn("yyy", logs.output[-1])

    def test_the_audit_line_cuts_the_unknown_names(self) -> None:
        with self.assertLogs("ktest_mcp"):
            server = build("read", PROFILES["read"], self.t)
        names = {"a" * 100: 1, "b\nfake line": 2}
        with self.assertLogs("ktest_mcp") as logs, self.assertRaises(ToolError):
            call(server, "node_file", {"node": "w1", "path": "/etc/hosts", **names})
        line = logs.output[-1]
        self.assertIn('unknown=2 ["' + "a" * (AUDIT_VALUE - 2) + " profile=read error", line)
        self.assertNotIn("\n", line)  # a name cannot start a new log line
        self.assertEqual(self.remote_argv(), [])


class NewReadToolTest(SiteTestCase):
    """The tools of the resource use, the Service endpoints, the units, the kernel, the images and the sandboxes
    against the fake site."""

    def test_top_nodes_and_top_pods(self) -> None:
        read = ReadTools(ToolContext(self.t, READ, None))
        nodes = read.k8s_top_nodes()
        self.assertEqual(
            nodes["items"],
            [{"node": "w1", "cpu_cores": 0.5, "memory_bytes": 1 << 30, "cpu_percent": 25, "memory_percent": 50}],
        )
        pods = read.k8s_top_pods()
        self.assertEqual([(p["node"], p["name"]) for p in pods["items"]], [("w1", "q"), ("w1", "p")])
        self.assertEqual((pods["truncated"], pods["failed_nodes"]), (False, None))
        self.assertEqual(pods["items"][1]["containers"], [{"name": "c", "cpu_cores": 0.001, "memory_bytes": 2048}])
        self.assertEqual([p["name"] for p in read.k8s_top_pods(node="w1", namespace="env")["items"]], ["p"])
        one = read.k8s_top_pods(limit=1)
        self.assertEqual((len(one["items"]), one["truncated"]), (1, True))
        with self.assertRaisesRegex(ToolError, "no node 'w9' in the API"):
            read.k8s_top_pods(node="w9")

    def test_nftables_chains_and_the_rules_of_a_chain(self) -> None:
        read = ReadTools(ToolContext(self.t, READ, None))
        chains = read.node_nftables_chains("w1")["items"]
        self.assertEqual(
            chains[0],
            {"family": "ip", "table": "filter", "chain": "INPUT", "type": "filter", "hook": "input", "priority": 0}
            | {"policy": "accept", "rule_count": 1},
        )
        self.assertEqual((chains[1]["chain"], chains[1]["hook"], chains[1]["rule_count"]), ("KUBE-FIREWALL", "", 0))
        self.assertEqual(read.node_nftables_chains("w1", family="ip6")["items"], [])
        rules = read.node_nftables("w1", "ip", "filter", "INPUT")
        self.assertEqual(
            rules,
            {"family": "ip", "table": "filter", "chain": "INPUT", "items": [
                {"handle": 3, "expr": "counter jump KUBE-FIREWALL", "packets": 7, "bytes": 420, "comment": ""}]},
        )  # fmt: skip
        self.assertEqual(read.node_nftables("w1", "ip", "filter", "KUBE-FIREWALL"), {
            "family": "ip", "table": "filter", "chain": "KUBE-FIREWALL", "items": []})  # fmt: skip
        self.assertIsNone(read.node_nftables("w1", "inet", "filter", "INPUT"))  # another family

    def test_link_stats_of_the_kernel_and_the_driver(self) -> None:
        read = ReadTools(ToolContext(self.t, READ, None))
        stats = read.node_link_stats("w1", "eth0")
        assert stats is not None
        self.assertEqual((stats["interface"], stats["driver_counters"]), ("eth0", True))
        self.assertEqual(
            stats["items"],
            [
                {"source": "kernel", "name": "rx_bytes", "value": 10},
                {"source": "kernel", "name": "rx_dropped", "value": 2},
                {"source": "kernel", "name": "tx_bytes", "value": 20},
                {"source": "driver", "name": "rx_missed", "value": 3},
                {"source": "driver", "name": "tx_timeout", "value": 0},
            ],
        )
        missed = read.node_link_stats("w1", "eth0", match="miss")
        assert missed is not None
        self.assertEqual([i["name"] for i in missed["items"]], ["rx_missed"])
        with self.assertRaisesRegex(ToolError, "match must have 1 to"):
            read.node_link_stats("w1", "eth0", match="")

    def test_kubelet_config_and_health(self) -> None:
        read = ReadTools(ToolContext(self.t, READ, None))
        config = read.k8s_kubelet_config("w1")
        assert config is not None
        self.assertEqual((config["node"], config["cgroup_driver"], config["max_pods"]), ("w1", "systemd", 110))
        self.assertEqual((config["eviction_hard"], config["feature_gates"]), ({"memory.available": "100Mi"}, {}))
        self.assertNotIn("raw", config)
        health = read.k8s_health()
        self.assertEqual((health["ready"], health["live"]), (True, True))
        self.assertEqual(
            health["items"][:2],
            [
                {"endpoint": "readyz", "name": "ping", "ok": True, "reason": ""},
                {"endpoint": "readyz", "name": "etcd", "ok": True, "reason": ""},
            ],
        )

    def test_top_pods_by_memory(self) -> None:
        read = ReadTools(ToolContext(self.t, READ, None))
        by_memory = read.k8s_top_pods(sort="memory")
        self.assertEqual([p["name"] for p in by_memory["items"]], ["p", "q"])  # q has no memory value
        self.assertEqual([p["name"] for p in read.k8s_top_pods(sort="memory", limit=1)["items"]], ["p"])
        with self.assertLogs("ktest_mcp"):
            server = build("read", READ, self.t)
        with self.assertLogs("ktest_mcp"), self.assertRaisesRegex(ToolError, "cpu.*memory"):
            call(server, "k8s_top_pods", {"sort": "disk"})  # the server checks the Literal

    def test_a_log_search_reads_without_tail(self) -> None:
        read = ReadTools(ToolContext(self.t, READ, None))
        self.assertEqual(
            read.node_container_logs("w1", "c1", match="x", context=1), {"tail": 200, "truncated": False, "text": ""}
        )
        scan = ["crictl", "logs", "--timestamps", "--since", "2026-12-20T10:00:00Z", "--limit-bytes", "16777217", "c1"]
        self.log.write_text("")
        read.node_container_logs("w1", "c1", since="2026-12-20T11:00:00.9+01:00", until="2026-12-20T10:05:00Z")
        self.assertEqual(self.remote_argv(), [SUDO + scan])

    def test_kernel_cmdline_apt_history_and_workloads(self) -> None:
        read = ReadTools(ToolContext(self.t, READ, None))
        cmdline = read.node_kernel_cmdline("w1")
        self.assertEqual((cmdline["params"]["console"], cmdline["params"]["quiet"]), ("ttyS0,115200", None))
        self.assertEqual(cmdline["params_all"]["console"], ["tty0", "ttyS0,115200"])
        history = read.node_apt_history("w1")["items"]
        self.assertEqual([e["start"] for e in history], ["2026-12-20 21:49:58", "2026-12-01 10:00:00"])
        self.assertEqual(
            history[1]["changes"][1],
            {
                "action": "install",
                "package": "libjq1",
                "arch": "amd64",
                "old_version": "",
                "new_version": "1.7.1-6",
                "automatic": True,
            },
        )
        self.assertEqual((history[1]["end"], history[1]["requested_by"]), ("2026-12-01 10:00:02", "ansible"))
        self.assertEqual(len(read.node_apt_history("w1", since="2026-12-02")["items"]), 1)
        self.assertEqual(read.node_apt_history("w1", package="curl")["items"][0]["changes"][0]["action"], "upgrade")
        for since in ("yesterday", "2026-12-02T00:00:00+00:00"):
            with self.subTest(since=since), self.assertRaises(ToolError):
                read.node_apt_history("w1", since=since)
        with self.assertRaises(ToolError):
            read.node_apt_history("w1", package="-o")
        workloads = read.k8s_workloads("Deployment")
        self.assertEqual(
            workloads["items"],
            [
                {
                    "kind": "Deployment",
                    "namespace": "ns",
                    "name": "web",
                    "desired": 2,
                    "ready": 1,
                    "updated": 2,
                    "available": 1,
                    "rolled_out": False,
                    "node_selector": {"kubernetes.io/hostname": "w1"},
                }
            ],
        )

    def test_pod_rows_tell_where_the_pod_can_run(self) -> None:
        pod = ReadTools(ToolContext(self.t, READ, None)).k8s_pods(namespace="env")["items"][0]
        self.assertEqual(
            (pod["owner"], pod["node_selector"], pod["tolerations"]),
            ("ReplicaSet/p-1", {"kubernetes.io/hostname": "w1"}, []),
        )
        self.assertEqual([(c["name"], c["image"], c["init"]) for c in pod["containers"]], [("c", "app:1", False)])
        self.assertNotIn("env", pod["containers"][0])  # a container row has no env

    def test_a_node_whose_kubelet_fails_has_an_error(self) -> None:
        read = ReadTools(ToolContext(self.t, READ, None))
        with mock.patch.object(self.t.k8s, "usage", side_effect=Error("w1: 503 the kubelet does not answer")):
            row = read.k8s_top_nodes()["items"][0]
            pods = read.k8s_top_pods()
        self.assertEqual(
            (row["cpu_cores"], row["cpu_percent"], row["error"]), (None, None, "w1: 503 the kubelet does not answer")
        )
        self.assertEqual((pods["items"], pods["failed_nodes"]), ([], "w1: w1: 503 the kubelet does not answer"))

    def test_service_endpoints(self) -> None:
        read = ReadTools(ToolContext(self.t, READ, None))
        found = read.k8s_service_endpoints("ns", "svc")
        assert found is not None
        self.assertEqual(
            {k: v for k, v in found.items() if k != "items"},
            {
                "namespace": "ns",
                "name": "svc",
                "type": "NodePort",
                "cluster_ip": "10.96.0.5",
                "ports": "http 80/TCP->8080:30080",
                "selector": "app=web",
            },
        )
        self.assertEqual([(e["ip"], e["ready"], e["terminating"], e["pod"]) for e in found["items"]],
                         [("10.244.0.5", True, False, "p"), ("10.244.0.6", False, True, "")])  # fmt: skip
        self.assertIsNone(read.k8s_service_endpoints("ns", "nosuch"))
        with self.assertRaisesRegex(ToolError, "not a Kubernetes Service name"):
            read.k8s_service_endpoints("ns", "a,b")

    def test_unit_conntrack_modules_and_sysctls(self) -> None:
        read = ReadTools(ToolContext(self.t, READ, None))
        unit = read.node_unit("w1", "kubelet")
        assert unit is not None
        self.assertEqual((unit["name"], unit["active_state"], unit["main_pid"], unit["restarts"]), ("kubelet.service",
            "active", 42, 1))  # fmt: skip
        self.assertIsNone(read.node_unit("w1", "nosuch"))
        with self.assertRaisesRegex(ToolError, "glob"):
            read.node_unit("w1", "kube*")
        table = read.node_conntrack("w1")
        assert table is not None
        self.assertEqual((table["count"], table["max"], table["drop"], table["early_drop"], table["invalid"]), (5, 100,
            3, 0, None))  # fmt: skip
        self.assertEqual(table["used_percent"], 5)
        modules = read.node_modules("w1", name="nf_")
        self.assertEqual([m["name"] for m in modules["items"]], ["nf_conntrack", "nf_nat"])
        self.assertEqual(modules["items"][0]["used_by"], ["nf_nat"])
        sysctls = read.node_sysctls("w1", ["net.ipv4.ip_forward", "net.nosuch"])
        self.assertEqual(sysctls["items"], [{"name": "net.ipv4.ip_forward", "value": "1"},
            {"name": "net.nosuch", "value": None}])  # fmt: skip
        for names in ([], ["net.x"] * (READ.bounds.sysctl_names + 1)):
            with self.assertRaisesRegex(ToolError, "names must have 1 to 50 names"):
                read.node_sysctls("w1", names)
        with self.assertRaisesRegex(ToolError, "not a sysctl name"):
            read.node_sysctls("w1", ["../../etc/shadow"])

    def test_images_and_sandboxes(self) -> None:
        read = ReadTools(ToolContext(self.t, READ, None))
        self.assertEqual(
            [i["tags"] for i in read.node_images("w1", name="pause")["items"]], [["registry.k8s.io/pause:3.9"]]
        )
        self.assertEqual(read.node_images("w1", name="nginx")["items"], [])
        with self.assertRaisesRegex(ToolError, "name must have 1 to 200 characters"):
            read.node_images("w1", name="x" * 201)
        sandboxes = read.node_sandboxes("w1", namespace="env", state="ready")
        self.assertEqual([(s["name"], s["state"]) for s in sandboxes["items"]], [("p", "ready")])
        self.assertEqual(read.node_sandboxes("w1", state="notready")["items"], [])

    def test_a_sandbox_has_no_last_applied_annotation(self) -> None:
        row = {"name": "p", "annotations": {LAST_APPLIED: '{"env": "secret"}', "a": "b"}}
        self.assertEqual(sandbox_row(row), {"name": "p", "annotations": {"a": "b"}})

    def test_quantities(self) -> None:
        for text, value in (("4", 4.0), ("3800m", 3.8), ("2Gi", 2.0 * 2**30), ("16318472Ki", 16318472 * 1024.0),
                            ("1e3", 1000.0), ("1.5k", 1500.0)):  # fmt: skip
            self.assertAlmostEqual(quantity(text) or 0.0, value, msg=text)
        for text in (None, "", "x", "4 m", "Gi"):
            self.assertIsNone(quantity(text), text)


class PrivilegedReadTest(SiteTestCase):
    """node_file_sudo and the field filters against the fake site, with the Limits of privileged-read."""

    def platform(self, profile: Profile) -> Platform:
        return self.enterContext(Platform(inventory=self.inventory, kubeconfig=self.kubeconfig, limits=profile.limits))

    def test_node_file_sudo_reads_under_sudo(self) -> None:
        tools = PrivilegedReadTools(ToolContext(self.platform(PRIVILEGED), PRIVILEGED, None))
        found = tools.node_file_sudo("w1", "/etc/kubernetes/manifests/kube-apiserver.yaml")
        self.assertEqual(
            found, {"truncated": False, "text": "the text of /etc/kubernetes/manifests/kube-apiserver.yaml"}
        )
        path = "/etc/kubernetes/manifests/kube-apiserver.yaml"
        self.assertEqual(self.remote_argv(), [SUDO + ["realpath", "-e", "--", path], SUDO + READ_FILE + [path]])

    def test_the_refused_paths_send_nothing(self) -> None:
        tools = PrivilegedReadTools(ToolContext(self.platform(PRIVILEGED), PRIVILEGED, None))
        for path in PrivilegedPathTest.NEVER:
            with self.assertRaises(ToolError, msg=path) as caught:
                tools.node_file_sudo("w1", path)
            self.assertIsInstance(caught.exception.__cause__, Refused)
        self.assertEqual(self.remote_argv(), [])

    def test_the_new_paths_are_read_in_privileged_read_and_refused_in_read(self) -> None:
        privileged = PrivilegedReadTools(ToolContext(self.platform(PRIVILEGED), PRIVILEGED, None))
        read = ReadTools(ToolContext(self.t, READ, None))
        for path in PrivilegedPathTest.NEW_PATHS:
            self.assertIsNotNone(privileged.node_file_sudo("w1", path), path)
            with self.assertRaises(ToolError, msg=path):
                read.node_file("w1", path)
        self.assertIsNotNone(privileged.node_file_sudo("w1", PrivilegedPathTest.POD_LOG))

    def test_without_files_secrets_the_key_material_stays(self) -> None:
        tools = PrivilegedReadTools(ToolContext(self.platform(PRIVILEGED), PRIVILEGED, None))
        config = tools.node_file_sudo("w1", "/etc/kubernetes/admin.conf")
        key = tools.node_file_sudo("w1", "/etc/kubernetes/pki/ca.key")
        assert config is not None and key is not None
        self.assertIn("client-key-data: S0VZ", config["text"])
        self.assertIn("token: abc", config["text"])
        self.assertIn("BEGIN PRIVATE KEY", key["text"])

    def test_with_files_secrets_the_key_material_goes(self) -> None:
        filtering = dataclasses.replace(PRIVILEGED, filters=READ.filters)
        tools = PrivilegedReadTools(ToolContext(self.platform(filtering), filtering, None))
        config = tools.node_file_sudo("w1", "/etc/kubernetes/admin.conf")
        assert config is not None
        self.assertNotIn("S0VZ", config["text"])
        self.assertNotIn("abc", config["text"])
        self.assertIn("server: https://10.0.0.1:6443", config["text"])
        self.assertEqual(config["truncated"], False)
        self.assertEqual(
            tools.node_file_sudo("w1", "/etc/kubernetes/pki/ca.key"), {"truncated": False, "text": REMOVED}
        )
        self.assertEqual(tools.node_file_sudo("w1", "/etc/kubernetes/bad.conf"), {"truncated": False, "text": REMOVED})

    def test_node_file_filters_as_node_file_sudo(self) -> None:
        filtering = dataclasses.replace(PRIVILEGED, filters=READ.filters)
        read = ReadTools(ToolContext(self.platform(filtering), filtering, None))
        self.assertEqual(read.node_file("w1", "/etc/kubernetes/pki/ca.key"), {"truncated": False, "text": REMOVED})
        config = read.node_file("w1", "/etc/kubernetes/admin.conf")
        assert config is not None
        self.assertNotIn("S0VZ", config["text"])

    def test_k8s_get_with_and_without_k8s_secrets(self) -> None:
        for profile, value in ((READ, REMOVED), (PRIVILEGED, "secret")):
            with self.subTest(filters=[f.name for f in profile.filters]):
                found = ReadTools(ToolContext(self.t, profile, None)).k8s_get("Pod", "p", "env")
                assert found is not None
                self.assertEqual(found["spec"]["containers"][0]["env"], [{"name": "TOKEN", "value": value}])
                self.assertNotIn("managedFields", found["metadata"])

    def test_include_raw_with_and_without_k8s_secrets(self) -> None:
        for profile, value in ((READ, REMOVED), (PRIVILEGED, "secret")):
            with self.subTest(filters=[f.name for f in profile.filters]):
                found = ReadTools(ToolContext(self.t, profile, None)).k8s_pods(namespace="env", include_raw=True)
                raw = found["items"][0]["raw"]
                self.assertEqual(raw["spec"]["containers"][0]["env"], [{"name": "TOKEN", "value": value}])
                self.assertNotIn("managedFields", raw["metadata"])


class HostileInputTest(SiteTestCase):
    """Each tool gets each HOSTILE value in each parameter, through the MCP server. A tool refuses the
    value, or the value goes to a node only inside one argument of an exact command. No tool sends a
    shell command."""

    def test_hostile_values_in_each_parameter(self) -> None:
        ci = mock.Mock()
        ci.build_log_lines.side_effect = no_lines
        ci.builds.return_value = Items([])
        with self.assertLogs("ktest_mcp"):
            # Many calls of each tool: no rate limit, so that each call reaches the tool.
            server = build("diagnose", dataclasses.replace(DIAGNOSE, rate_limit=None), self.t, ci)
        tools = listed(server)
        reached = 0
        for name, tool in sorted(tools.items()):
            params = tool.input_schema.get("properties", {})
            for param in params:
                for value in HOSTILE:
                    args = dict(BASE_ARGS[name], **{param: hostile_value(param, value)})
                    reached += self.check_call(server, name, args, value)
        self.assertGreater(reached, 5)  # values reach a node: the test checks real commands

    def check_call(self, server: MCPServer, name: str, args: dict[str, Any], value: str) -> int:
        """Call the tool, and check the commands. Returns the count of commands that hold the value."""
        self.log.write_text("")
        self.api.calls.clear()
        with self.assertLogs("ktest_mcp"):
            try:
                call(server, name, args)
            except ToolError:
                pass  # the tool or the validation refuses the value
        reached = 0
        for argv in self.remote_argv():
            where = f"{name} {argv[:6]}"
            self.assertNotIn("sh", argv[:4], f"{where}: a shell command")
            options = argv[: argv.index("--")] if "--" in argv else argv  # after "--", no word is an option
            for word in options:
                if word.startswith("-") and value in word:
                    self.assertTrue(word.startswith("--") and word.endswith("=" + value), f"{where}: {word}")
            if value in " ".join(argv):
                self.assertTrue(any(value in word for word in argv), where)
                reached += 1
        for method, path in self.api_calls():
            self.assertEqual(method, "GET", f"{name}: {path}")
            if NODE_PROXY.fullmatch(path):
                continue  # a fixed proxy path: a node name is one segment
            segments = path.split("?")[0].split("/")
            self.assertFalse(set(segments) & set(STREAMS), f"{name}: {path}")
        return reached

    def test_a_value_of_a_wrong_form_goes_to_the_agent(self) -> None:
        with self.assertRaisesRegex(ToolError, "not a systemd unit name"):
            ReadTools(ToolContext(self.t, READ, None)).node_journal("w1", units=["kubelet; id"])
        self.assertEqual(self.commands(), [])


# The text and list arguments that take an empty value, with the reason. Each other one refuses it: "" or []
# never means "all". To get all, the agent leaves out the argument.
EMPTY_ALLOWED: dict[tuple[str, str], str] = {}


class ConsistencyTest(SiteTestCase):
    """The same answer for the same situation in each tool: an empty value is an error, a value outside a fixed
    set is an error, and a thing that does not exist is null."""

    def servers(self) -> list[MCPServer]:
        """The servers of the profiles diagnose and privileged-read, with no rate limit. Their Concourse is
        not there: ktest-api checks the names before it sends a request."""
        ci = concourse.Concourse("http://127.0.0.1:9", "user", "password", timeout=2)
        with self.assertLogs("ktest_mcp"):
            return [
                build(name, dataclasses.replace(PROFILES[name], rate_limit=None), self.t, ci)
                for name in ("diagnose", "privileged-read")
            ]

    def test_an_empty_value_is_refused_in_each_tool(self) -> None:
        checked = 0
        for server in self.servers():
            for name, tool in sorted(listed(server).items()):
                for param, value in empty_values(tool.input_schema):
                    if (name, param) in EMPTY_ALLOWED:
                        continue
                    args = dict(BASE_ARGS[name], **{param: value})
                    with self.subTest(tool=name, param=param), self.assertLogs("ktest_mcp"):
                        with self.assertRaises(ToolError):
                            call(server, name, args)
                    checked += 1
        self.assertGreater(checked, 80)  # the test reaches each text argument

    def test_a_state_outside_the_cri_states_is_refused(self) -> None:
        server = self.servers()[0]
        tools = listed(server)
        for name, states in (
            ("node_containers", ["created", "running", "exited", "unknown"]),
            ("node_sandboxes", ["ready", "notready"]),
        ):
            prop = tools[name].input_schema["properties"]["state"]
            self.assertIn({"enum": states, "type": "string"}, prop["anyOf"], name)  # the agent sees the states
        for name, state in (("node_containers", "bogus"), ("node_containers", "exited; id"), ("node_sandboxes", "x")):
            with self.subTest(tool=name, state=state), self.assertLogs("ktest_mcp"), self.assertRaises(ToolError):
                call(server, name, {"node": "w1", "state": state})
        self.assertEqual(self.remote_argv(), [])

    def test_node_containers_matches_a_name_as_literal_text(self) -> None:
        server = self.servers()[0]
        for args in ({"name": "--all"}, {"pod": "--all"}):
            with self.assertLogs("ktest_mcp"):
                self.assertEqual(answer(server, "node_containers", dict(args, node="w1")), {"items": []})
        self.assertNotIn("--all", [word for argv in self.remote_argv() for word in argv])

    def test_each_interface_tool_gives_null_for_a_missing_interface(self) -> None:
        server = self.servers()[0]
        for name in ("node_link", "node_link_stats", "node_fdb", "node_neighbors"):
            with self.subTest(tool=name), self.assertLogs("ktest_mcp"):
                self.assertIsNone(answer(server, name, {"node": "w1", "interface": "nosuch0"}))
                self.assertIsNotNone(answer(server, name, {"node": "w1", "interface": "eth0"}))

    def test_k8s_list_takes_namespace_or_all_namespaces(self) -> None:
        read = ReadTools(ToolContext(self.t, READ, None))
        with self.assertRaisesRegex(ToolError, "namespace or all_namespaces"):
            read.k8s_list("Pod", namespace="ns", all_namespaces=True)
        self.assertEqual(self.api_calls(), [])


class ProbeToolTest(SiteTestCase):
    """The probe tools against the fake site: the pods come from the API, and the commands run in the
    network namespace of the pod with nsenter, under sudo."""

    NSENTER = SUDO + ["nsenter", "--net=/proc/42/ns/net", "--"]
    PING = ["ping", "-n", "-c", "3", "-i", "0.2", "-W", "2"]

    def in_pod(self) -> list[list[str]]:
        """The commands that ran in the network namespace of a pod, without the nsenter prefix."""
        return [argv[len(self.NSENTER) :] for argv in self.remote_argv() if argv[: len(self.NSENTER)] == self.NSENTER]

    def test_pod_probe_sends_fixed_pings_to_the_address_of_the_pod(self) -> None:
        found = ProbeTools(ToolContext(self.t, DIAGNOSE, None)).pod_probe(**POD_ARGS, mtu=1400)
        self.assertEqual((found["from"], found["to"], found["address"]), ("env/p", "env/p", "10.244.0.5"))
        self.assertEqual((found["sent"], found["received"], found["loss_percent"]), (3, 3, 0.0))
        self.assertEqual((found["out_interface"], found["rtt_avg"]), ("eth0", 0.2))
        self.assertTrue(found["mtu"]["name"].startswith("path MTU 1400"))
        self.assertEqual(
            self.in_pod(),
            [
                ["ip", "-j", "route", "get", "10.244.0.5"],
                self.PING + ["10.244.0.5"],
                self.PING + ["-M", "do", "-s", "1372", "10.244.0.5"],
                self.PING + ["-M", "do", "-s", "1373", "10.244.0.5"],
            ],
        )
        self.assertEqual([m for m, _ in self.api_calls()], ["GET", "GET"])

    def test_pod_path_also_runs_tcpdump_in_the_target(self) -> None:
        found = ProbeTools(ToolContext(self.t, DIAGNOSE, None)).pod_path(**POD_ARGS)
        self.assertEqual((found["received"], found["arrivals"]), (3, []))
        commands = self.in_pod()
        tcpdump = [c for c in commands if c[:2] == ["sh", "-c"]]
        self.assertEqual(len(tcpdump), 1)
        self.assertIn("-s 96", tcpdump[0][2])  # only the headers
        self.assertEqual(tcpdump[0][3:], ["sh", "4", "3", "icmp[icmptype] = icmp-echo and dst host 10.244.0.5"])
        self.assertIn(self.PING + ["10.244.0.5"], commands)

    def test_pod_dns_asks_the_dns_server_of_the_pod(self) -> None:
        found = ProbeTools(ToolContext(self.t, DIAGNOSE, None)).pod_dns(
            "env", "p", "kubernetes.default.svc.cluster.local"
        )
        self.assertEqual((found["pod"], found["node"], found["server"]), ("env/p", "w1", "10.96.0.10"))
        self.assertEqual((found["rcode"], found["answers"], found["time_ms"]), ("NOERROR", ["10.96.0.1"], 1.0))
        dig = ["dig", "+yaml", "+time=2", "+tries=2", "-t", "A", "@10.96.0.10", "kubernetes.default.svc.cluster.local"]
        self.assertEqual(self.in_pod(), [dig])

    def test_pod_dns_gives_nxdomain_and_timeout_as_results(self) -> None:
        tools = ProbeTools(ToolContext(self.t, DIAGNOSE, None))
        self.assertEqual(tools.pod_dns("env", "p", "nothere.default.svc.cluster.local")["rcode"], "NXDOMAIN")
        found = tools.pod_dns("env", "p", "kubernetes.default", "SRV", server="10.96.0.99")
        self.assertEqual((found["server"], found["rcode"], found["time_ms"]), ("10.96.0.99", "timeout", None))
        self.assertEqual(self.in_pod()[-1][-4:], ["-t", "SRV", "@10.96.0.99", "kubernetes.default"])

    def test_pod_dns_refusals(self) -> None:
        tools = ProbeTools(ToolContext(self.t, DIAGNOSE, None))
        for args in (("a;b", "A", None), ("x", "MX", None), ("x", "A", "10.96.0.300"), ("x", "A", "-p 54")):
            with self.assertRaises(ToolError):
                tools.pod_dns("env", "p", *args)  # ty: ignore[invalid-argument-type]  # a wrong type
        with self.assertRaisesRegex(ToolError, "no pod env/nosuch"):
            tools.pod_dns("env", "nosuch", "x")
        self.assertEqual(self.in_pod(), [])

    def test_refusals(self) -> None:
        tools = ProbeTools(ToolContext(self.t, DIAGNOSE, None))
        for mtu in (0, 67, 9217):
            with self.assertRaisesRegex(ToolError, "mtu must be 68 to 9216"):
                tools.pod_probe(**POD_ARGS, mtu=mtu)
        with self.assertRaisesRegex(ToolError, "no pod env/nosuch"):
            tools.pod_path("env", "p", "env", "nosuch")
        with self.assertRaises(ToolError):
            tools.pod_probe("env", "p", "env", "../x")
        self.assertEqual(self.in_pod(), [])


class SignatureTest(unittest.TestCase):
    def test_kind_is_closed(self) -> None:
        for fn in (ReadTools.k8s_get, ReadTools.k8s_list):
            self.assertIn("Literal", str(inspect.signature(fn).parameters["kind"].annotation))


if __name__ == "__main__":
    unittest.main()
