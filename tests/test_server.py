"""The MCP server: its profiles and tools, the values that they refuse, and the commands that they send."""

import asyncio
import dataclasses
import inspect
import threading
import time
import unittest
from collections.abc import Generator
from typing import Any
from unittest import mock

from _fake import SiteTestCase
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from ktest_api import Error, Event, Journal, JSONError, K8sNode, ReadOnlyError
from ktest_mcp.files import file_refusal
from ktest_mcp.limits import RateLimit
from ktest_mcp import profiles
from ktest_mcp.profiles import PROFILES, Profile
from ktest_mcp.redact import REMOVED, api_version, redact
from ktest_mcp.server import build, open_platform
from ktest_mcp.tools import CERTIFICATES, K8sWriteTools, ReadTools, ask, event_row, node_row, tool_names

READ_NAMES = set(tool_names(ReadTools))
WRITE_NAMES = set(tool_names(K8sWriteTools))
READ = PROFILES["read"]
WRITE = PROFILES["k8s-write"]

# The arguments of each tool for the exact commands. HostileInputTest changes one argument at a time.
BASE_ARGS: dict[str, dict[str, Any]] = {
    "nodes": {},
    "node_journal": {"node": "w1"},
    "node_file": {"node": "w1", "path": "/etc/hostname"},
    "node_processes": {"node": "w1"},
    "node_packages": {"node": "w1"},
    "node_kernel_problems": {"node": "w1"},
    "node_journal_boots": {"node": "w1"},
    "node_resources": {"node": "w1"},
    "node_filesystems": {"node": "w1"},
    "node_certificates": {"node": "w1"},
    "node_iptables": {"node": "w1"},
    "node_containers": {"node": "w1"},
    "node_interfaces": {"node": "w1"},
    "node_units": {"node": "w1"},
    "k8s_get": {"kind": "ConfigMap", "name": "cm", "namespace": "ns"},
    "k8s_list": {"kind": "Pod", "namespace": "ns"},
    "k8s_logs": {"namespace": "ns", "pod": "p"},
    "k8s_events": {},
    "k8s_nodes": {},
    "k8s_pods": {},
    "ci_build_log": {"pipeline": "p", "job": "j", "build_number": 1},
    "k8s_rollout_restart": {"kind": "Deployment", "name": "web", "namespace": "shop"},
    "k8s_scale": {"kind": "Deployment", "name": "web", "namespace": "shop", "replicas": 2},
    "k8s_cordon": {"node": "w1"},
    "k8s_uncordon": {"node": "w1"},
}

SUDO = ["sudo", "-n", "--"]
JOURNAL = ["journalctl", "-o", "json", "--no-pager", "--output-fields=MESSAGE,_SYSTEMD_UNIT,SYSLOG_IDENTIFIER"]
CLOCK = [["date", "+%s.%N"], ["cat", "/proc/uptime"]]
PS = ["ps", "-eo", "pid=,ppid=,etimes=,stat=,comm:15=,args="]
KERNEL_PROBLEMS = (
    "blocked for more than|hung_task|Out of memory|oom-kill|Killed process|Oops|BUG:|soft lockup|hard LOCKUP|"
    "Call Trace|segfault|I/O error|EXT4-fs error|XFS.*error|nf_conntrack: table full|NETDEV WATCHDOG"
)
UNIT_FIELDS = (
    "Id,LoadState,ActiveState,SubState,Result,NRestarts,InactiveExitTimestampMonotonic,"
    "ExecMainStartTimestampMonotonic,ActiveEnterTimestampMonotonic,ActiveExitTimestampMonotonic,"
    "InactiveEnterTimestampMonotonic"
)

# The exact commands of each read tool with BASE_ARGS on the fake site, as the node splits them.
COMMANDS: dict[str, list[list[str]]] = {
    "nodes": [],
    "node_journal": [SUDO + JOURNAL + ["-b", "0", "-n", "1000"]],
    "node_file": [["head", "-c", "65537", "--", "/etc/hostname"]],
    "node_processes": [PS],
    "node_packages": [
        ["dpkg-query", "-W", "-f", "${Package}\\t${Version}\\t${Architecture}\\t${db:Status-Abbrev}\\n", "--", "*"]
    ],
    "node_kernel_problems": [SUDO + JOURNAL + ["-b", "0", "-k", "--case-sensitive=true", "-g", KERNEL_PROBLEMS]],
    "node_journal_boots": [SUDO + ["env", "TZ=UTC", "journalctl", "--list-boots", "--no-pager"]],
    "node_resources": [
        SUDO + ["cat", "--", f]
        for f in (
            "/proc/meminfo",
            "/proc/loadavg",
            "/sys/devices/system/cpu/online",
            "/proc/pressure/cpu",
            "/proc/pressure/memory",
            "/proc/pressure/io",
        )
    ],
    "node_filesystems": [["df", "-B1", "--output=source,fstype,size,used,avail,itotal,iused,target"]],
    "node_certificates": [
        SUDO + ["openssl", "x509", "-noout", "-subject", "-issuer", "-enddate", "-in", c] for c in CERTIFICATES
    ],
    "node_iptables": [SUDO + ["iptables-save", "-t", "filter"]],
    "node_containers": [SUDO + ["crictl", "ps", "-a", "-o", "json"], *CLOCK],
    "node_interfaces": [["ip", "-j", "-d", "addr", "show"]],
    "node_units": [
        ["systemctl", "list-units", "--all", "--plain", "--no-legend", "--no-pager"],
        ["systemctl", "show", "-p", UNIT_FIELDS, "--"],
    ],
    "k8s_get": [],
    "k8s_list": [],
    "k8s_logs": [],
    "k8s_events": [],
    "k8s_nodes": [],
    "k8s_pods": [],
    "ci_build_log": [],
}
# The exact API calls of each tool with BASE_ARGS, without the discovery of the kinds. A call without a
# limit gets the limit of the profile.
API_CALLS: dict[str, list[tuple[str, str]]] = {
    "k8s_get": [("GET", "/api/v1/namespaces/ns/configmaps/cm")],
    "k8s_list": [("GET", "/api/v1/namespaces/ns/pods?limit=501")],
    "k8s_logs": [("GET", "/api/v1/namespaces/ns/pods/p/log?tailLines=2000&limitBytes=1048576")],
    "k8s_events": [("GET", "/api/v1/events?limit=501")],
    "k8s_nodes": [("GET", "/api/v1/nodes?limit=501")],
    "k8s_pods": [("GET", "/api/v1/pods?limit=501")],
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
]


def fail() -> None:
    raise Error("node1: journalctl: no permission")


def no_lines(*_: object, **__: object) -> Generator[str, None, None]:
    yield from ()


def iter_lines(lines: list[str]) -> Generator[str, None, None]:
    yield from lines


def counted_lines(count: int, read: list[int]) -> Generator[str, None, None]:
    """count log lines; read records each line that the caller takes."""
    for i in range(1, count + 1):
        read.append(i)
        yield f"line {i}"


def hostile_value(param: str, value: str) -> Any:
    """The value for a parameter: a list for units, a path under /var/log for path, else the value."""
    if param == "units":
        return [value]
    if param == "path":
        return "/var/log/" + value
    return value


def call(server: MCPServer, name: str, args: dict[str, Any]) -> Any:
    return asyncio.run(server.call_tool(name, args))


def listed(server: MCPServer) -> dict[str, Any]:
    return {t.name: t for t in asyncio.run(server.list_tools())}


def no_nodes() -> mock.Mock:
    api = mock.Mock()
    api.nodes = []
    return api


def discovery(path: str) -> bool:
    """True for a discovery call of the client: /api/v1 or /apis/<group>/<version>."""
    words = path.split("?")[0].strip("/").split("/")
    return words == ["api", "v1"] or (len(words) == 3 and words[0] == "apis")


class ProfileTest(unittest.TestCase):
    def test_each_tool_is_in_one_class(self) -> None:
        self.assertEqual(READ_NAMES & WRITE_NAMES, set())
        self.assertEqual(WRITE_NAMES, {"k8s_rollout_restart", "k8s_scale", "k8s_cordon", "k8s_uncordon"})
        self.assertEqual(set(BASE_ARGS), READ_NAMES | WRITE_NAMES)

    def test_the_profile_read_offers_only_the_read_tools(self) -> None:
        with self.assertLogs("ktest_mcp") as logs:
            tools = listed(build("read", PROFILES["read"], no_nodes(), ci=mock.Mock()))
        self.assertEqual(set(tools), READ_NAMES)
        self.assertTrue(all(t.annotations and t.annotations.read_only_hint is True for t in tools.values()))
        self.assertIn(f"profile read: {len(READ_NAMES)} tools ({len(READ_NAMES)} read)", logs.output[-1])

    def test_the_profile_k8s_write_offers_both(self) -> None:
        with self.assertLogs("ktest_mcp") as logs:
            tools = listed(build("k8s-write", PROFILES["k8s-write"], no_nodes(), ci=mock.Mock()))
        self.assertEqual(set(tools), READ_NAMES | WRITE_NAMES)
        for name in WRITE_NAMES:
            hint = tools[name].annotations
            self.assertTrue(hint and hint.read_only_hint is False and hint.destructive_hint is True, name)
        for name in READ_NAMES:
            hint = tools[name].annotations
            self.assertTrue(hint and hint.read_only_hint is True, name)
        total = len(READ_NAMES) + len(WRITE_NAMES)
        self.assertIn(f"profile k8s-write: {total} tools ({len(READ_NAMES)} read, 4 k8s-write)", logs.output[-1])

    def test_no_ci_tool_without_a_concourse(self) -> None:
        with self.assertLogs("ktest_mcp"):
            tools = listed(build("read", PROFILES["read"], no_nodes()))
        self.assertEqual(set(tools), READ_NAMES - {"ci_build_log"})

    def test_the_exclude_files_of_each_profile(self) -> None:
        self.assertEqual(set(PROFILES), {"read", "k8s-write"})
        for profile in PROFILES.values():
            for glob in (
                "/etc/shadow*",
                "/etc/sudoers*",
                "/etc/ssh/*key*",
                "/etc/kubernetes/*.conf",
                "*.key",
                "*token*",
            ):
                self.assertIn(glob, profile.exclude_files)
        self.assertEqual(PROFILES["read"].exclude_files, PROFILES["k8s-write"].exclude_files)
        self.assertEqual(len(PROFILES["read"].exclude_files), 20)
        self.assertEqual(PROFILES["read"].tools, (ReadTools,))
        self.assertEqual(PROFILES["k8s-write"].tools, (ReadTools, K8sWriteTools))

    def test_each_profile_gives_each_field(self) -> None:
        fields = dataclasses.fields(Profile)
        self.assertTrue(all(f.default is dataclasses.MISSING for f in fields))
        source = inspect.getsource(profiles)
        for name in PROFILES:
            entry = source.split(f'"{name}": Profile(', 1)[1].split("\n    ),", 1)[0]
            for f in fields:
                self.assertIn(f"\n        {f.name}=", entry, (name, f.name))

    def test_a_stricter_profile_changes_the_tools(self) -> None:
        strict = dataclasses.replace(
            WRITE,
            read_kinds=("Pod",),
            protected_namespaces=(*WRITE.protected_namespaces, "shop"),
            max_items=5,
            max_replicas=2,
            file_dirs=("/etc/",),
        )
        api = no_nodes()
        read, write = ReadTools(api, strict), K8sWriteTools(api, strict)
        with self.assertRaisesRegex(ToolError, "the profile does not read the kind ConfigMap; the kinds: Pod"):
            read.k8s_get("ConfigMap", "cm", "ns")
        with self.assertRaisesRegex(ToolError, "max_items must be from 1 to 5"):
            read.k8s_pods(max_items=6)
        with self.assertRaisesRegex(ToolError, "node_file reads only under /etc/"):
            read.node_file("w1", "/var/log/syslog")
        with self.assertRaisesRegex(ToolError, "the write tools do not change objects in shop"):
            write.k8s_rollout_restart("Deployment", "web", "shop")
        with self.assertRaisesRegex(ToolError, "replicas must be from 0 to 2"):
            write.k8s_scale("Deployment", "web", "other", 3)
        self.assertEqual(api.k8s.mock_calls, [])
        self.assertEqual(api.node.mock_calls, [])

    def test_node_file_reads_the_exclude_files_of_its_profile(self) -> None:
        api = mock.Mock()
        tools = ReadTools(api, dataclasses.replace(READ, exclude_files=("/etc/app/*",)))
        with self.assertRaisesRegex(ToolError, "the profile of the server excludes the file"):
            tools.node_file("w1", "/etc/app/conf")
        api.node.assert_not_called()


class ReadOnlyWiredTest(SiteTestCase):
    """In the profile read, the Kubernetes client of the server is read-only."""

    def options(self, profile: str, known_hosts: str | None = None) -> mock.Mock:
        return mock.Mock(
            inventory=self.inventory,
            kubeconfig=self.kubeconfig,
            ssh_key=None,
            context=None,
            user=None,
            profile=profile,
            known_hosts=known_hosts,
        )

    def test_known_hosts_makes_ssh_check_the_host_keys(self) -> None:
        for known_hosts, expected in (
            (None, "StrictHostKeyChecking=no"),
            ("/k/known_hosts", "StrictHostKeyChecking=yes"),
        ):
            with self.subTest(known_hosts=known_hosts), open_platform(self.options("read", known_hosts), READ) as api:
                ReadTools(api, READ).node_file("w1", "/etc/hostname")
                argv = self.ssh_argv()[-1]
                self.assertIn(expected, argv)
                if known_hosts:
                    self.assertIn(f"UserKnownHostsFile={known_hosts}", argv)
                    self.assertNotIn("UserKnownHostsFile=/dev/null", argv)

    def test_a_write_in_the_profile_read_raises_read_only_error(self) -> None:
        with open_platform(self.options("read"), READ) as api:
            self.api.calls.clear()
            with self.assertRaises(ToolError) as caught:
                K8sWriteTools(api, WRITE).k8s_rollout_restart("Deployment", "web", "shop")
        self.assertIsInstance(caught.exception.__cause__, ReadOnlyError)
        self.assertEqual([m for m, _ in self.api_calls() if m != "GET"], [])

    def test_the_read_only_setting_of_the_profile_reaches_the_platform(self) -> None:
        self.assertEqual((READ.read_only, WRITE.read_only), (True, False))
        with open_platform(self.options("k8s-write"), dataclasses.replace(WRITE, read_only=True)) as api:
            with self.assertRaises(ToolError) as caught:
                K8sWriteTools(api, WRITE).k8s_cordon("w1")
        self.assertIsInstance(caught.exception.__cause__, ReadOnlyError)

    def test_a_write_in_the_profile_k8s_write_reaches_the_api(self) -> None:
        with open_platform(self.options("k8s-write"), WRITE) as api:
            self.api.calls.clear()
            with self.assertRaisesRegex(ToolError, "the fake API only reads"):
                K8sWriteTools(api, WRITE).k8s_cordon("w1")
        self.assertIn("PATCH", [m for m, _ in self.api_calls()])


class WriteToolTest(unittest.TestCase):
    def test_the_write_tools(self) -> None:
        api = mock.Mock()
        tools = K8sWriteTools(api, WRITE)
        self.assertEqual(tools.k8s_rollout_restart("Deployment", "web", "shop"), {"restarted": "Deployment/shop/web"})
        api.k8s.rollout_restart.assert_called_once_with("Deployment", "web", "shop")
        self.assertEqual(
            tools.k8s_scale("StatefulSet", "db", "shop", 3), {"scaled": "StatefulSet/shop/db", "replicas": 3}
        )
        api.k8s.scale.assert_called_once_with("StatefulSet", "db", "shop", 3)
        self.assertEqual(tools.k8s_cordon("w1"), {"cordoned": "w1"})
        api.k8s.cordon.assert_called_once_with("w1")
        self.assertEqual(tools.k8s_uncordon("w1"), {"uncordoned": "w1"})
        api.k8s.uncordon.assert_called_once_with("w1")

    def test_the_limits_of_the_write_tools(self) -> None:
        api = mock.Mock()
        tools = K8sWriteTools(api, WRITE)
        for namespace in ("kube-system", "kube-public", "kube-node-lease"):
            with self.assertRaisesRegex(ToolError, f"do not change objects in {namespace}"):
                tools.k8s_rollout_restart("Deployment", "coredns", namespace)
            with self.assertRaisesRegex(ToolError, f"do not change objects in {namespace}"):
                tools.k8s_scale("Deployment", "coredns", namespace, 1)
        for replicas in (-1, 11):
            with self.assertRaisesRegex(ToolError, "replicas must be from 0 to 10"):
                tools.k8s_scale("Deployment", "web", "shop", replicas)
        with self.assertRaisesRegex(ToolError, "a Deployment or a StatefulSet"):
            tools.k8s_scale("ReplicaSet", "web", "shop", 1)  # ty: ignore[invalid-argument-type]
        api.k8s.rollout_restart.assert_not_called()
        api.k8s.scale.assert_not_called()


class ServerTest(unittest.TestCase):
    def test_ci_log_without_color_codes_and_only_the_tail(self) -> None:
        ci = mock.Mock()
        ci.build_log_lines.return_value = iter_lines(["\x1b[32mfetching\x1b[0m\r", "one\r", "two\r"])
        out = ReadTools(mock.Mock(), READ, ci=ci).ci_build_log("deploy", "rollout", build_number=3, attempt=1, lines=2)
        self.assertEqual(out, {"found": True, "read": 3, "truncated": False, "log": "one\ntwo"})
        ci.build_log_lines.assert_called_once_with("deploy", "rollout", build=3, attempt=1)
        ci.build_log_lines.return_value = None
        self.assertEqual(
            ReadTools(mock.Mock(), READ, ci=ci).ci_build_log("deploy", "rollout", build_number=9), {"found": False}
        )

    def test_ci_log_from_a_line_stops_reading(self) -> None:
        ci = mock.Mock()
        read: list[int] = []
        ci.build_log_lines.return_value = counted_lines(1000, read)
        out = ReadTools(mock.Mock(), READ, ci=ci).ci_build_log("p", "j", build_number=1, start=10, lines=3)
        self.assertEqual(out["log"], "line 10\nline 11\nline 12")
        self.assertEqual((out["read"], len(read)), (12, 12))  # the other lines are not read

    def test_ci_log_lines_that_match(self) -> None:
        ci = mock.Mock()
        ci.build_log_lines.return_value = iter_lines(["ok", "error: disk full", "ok", "error: timeout"])
        out = ReadTools(mock.Mock(), READ, ci=ci).ci_build_log("p", "j", build_number=1, match="error")
        self.assertEqual(out["log"], "2: error: disk full\n4: error: timeout")

    def test_event_and_node_rows(self) -> None:
        event = {
            "type": "Warning",
            "reason": "BackOff",
            "message": "restarting",
            "lastTimestamp": "t1",
            "involvedObject": {"kind": "Pod", "namespace": "ns", "name": "p"},
        }
        self.assertEqual(event_row(Event.from_raw(event))["object"], "Pod/ns/p")
        self.assertEqual(event_row(Event.from_raw(event))["count"], 1)
        node: dict[str, Any] = {
            "metadata": {"name": "n1"},
            "spec": {"unschedulable": True},
            "status": {"conditions": [{"type": "Ready", "status": "True"}]},
        }
        row = node_row(K8sNode.from_raw(node))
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
        row = node_row(K8sNode.from_raw(full))
        self.assertEqual(row["taints"], [{"key": "k", "value": "", "effect": "NoSchedule"}])
        self.assertEqual(
            row["conditions"][0],
            {"type": "Ready", "status": "True", "reason": "KubeletReady", "lastTransitionTime": "t2"},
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
            api.node.return_value.file.side_effect = lambda path, m=meminfo, la=loadavg: {
                "/proc/meminfo": m,
                "/proc/loadavg": la,
            }.get(path)
            with self.subTest(meminfo=meminfo, loadavg=loadavg):
                with self.assertRaisesRegex(ToolError, why) as caught:
                    ReadTools(api, READ).node_resources("w1")
                self.assertIsInstance(caught.exception.__cause__, JSONError)

    def test_a_wrong_node_name_goes_to_the_agent(self) -> None:
        api = mock.Mock()
        api.node.return_value = None
        api.nodes = []
        with self.assertRaisesRegex(ToolError, "no node 'x'"):
            ReadTools(api, READ).node_file("x", "/etc/hostname")


class RefusalTest(unittest.TestCase):
    def test_files_that_node_file_reads(self) -> None:
        for path in ("/etc/hostname", "/proc/sys/net/ipv4/ip_forward", "/sys/class/net/eth0/mtu", "/var/log/syslog"):
            self.assertIsNone(file_refusal(path, READ.file_dirs, READ.exclude_files), path)

    def test_files_that_node_file_refuses(self) -> None:
        for path in (
            "etc/hostname",
            "/etc/../root/.ssh/id_ed25519",
            "/etc//hostname",
            "/etc/./hostname",
            "/root/.bashrc",
            "/home/u/.kube/config",
            "/etc/shadow",
            "/etc/sudoers.d/x",
            "/etc/ssh/ssh_host_ed25519_key",
            "/etc/kubernetes/admin.conf",
            "/etc/kubernetes/pki/ca.key",
            "/proc/1/environ",
            "/proc/self/task/1/environ",
            "/proc/1/mem",
            "/proc/kmsg",
            "/sys/kernel/tracing/trace_pipe",
            "/sys/kernel/debug/tracing/trace_pipe",
            "/sys/kernel/debug",
            "/proc/self/root/root/.ssh/id_rsa",
            "/etc/app/DB_PASSWORD",
        ):
            self.assertIsNotNone(file_refusal(path, READ.file_dirs, READ.exclude_files), path)

    def test_stream_files_are_refused_without_exclude_files(self) -> None:
        for path in ("/proc/kmsg", "/proc/1/environ", "/sys/kernel/tracing/trace_pipe"):
            self.assertIsNotNone(file_refusal(path, READ.file_dirs, ()), path)
        self.assertIsNone(file_refusal("/etc/shadow", READ.file_dirs, ()))  # only the profile excludes it

    def test_journal_text_is_literal(self) -> None:
        api = mock.Mock()
        api.node.return_value.journal.entries.return_value = Journal()
        ReadTools(api, READ).node_journal("n1", text="a.b (c)")
        self.assertEqual(api.node.return_value.journal.entries.call_args.kwargs["grep"], r"a\.b\ \(c\)")

    def test_no_secrets_from_kubernetes(self) -> None:
        api = mock.Mock()
        for kind in ("Secret", "secret", "v1/Secret"):
            with self.assertRaisesRegex(ToolError, "the profile does not read the kind"):
                ReadTools(api, READ).k8s_get(kind, "x", "ns")  # ty: ignore[invalid-argument-type]
            with self.assertRaisesRegex(ToolError, "the profile does not read the kind"):
                ReadTools(api, READ).k8s_list(kind)  # ty: ignore[invalid-argument-type]
            with self.assertRaisesRegex(ToolError, "the tools do not read the kind"):
                api_version(kind)
        api.k8s.get.assert_not_called()
        api.k8s.list.assert_not_called()

    def test_limits_of_the_tools(self) -> None:
        tools = ReadTools(mock.Mock(), READ)
        wrong: list[tuple[str, dict[str, Any]]] = [
            ("node_journal", {"node": "n1", "text": "x" * 201}),
            ("node_journal", {"node": "n1", "max_entries": 100000}),
            ("node_iptables", {"node": "n1", "max_rules": 0}),
            ("k8s_logs", {"namespace": "ns", "pod": "p", "tail": 0}),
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
        self.assertIn("call nodes {} profile=read error size=0", logs.output[-1])


class Overlap:
    """A fake read that takes 0.2 s. It records the most reads that ran at the same time."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.running = 0
        self.most = 0

    def __call__(self) -> list[Any]:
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


class MaxItemsTest(unittest.TestCase):
    def test_the_api_sends_max_items_plus_one(self) -> None:
        api = no_nodes()
        api.k8s.nodes.return_value = [K8sNode.from_raw({"metadata": {"name": n}}) for n in ("a", "b")]
        api.k8s.pods.return_value = api.k8s.events.return_value = []
        read = ReadTools(api, READ)
        found = read.k8s_nodes(max_items=1)
        self.assertEqual((found["more"], [n["name"] for n in found["items"]]), (True, ["a"]))
        self.assertEqual(read.k8s_pods(max_items=5), {"more": False, "items": []})
        self.assertEqual(read.k8s_events(max_items=500), {"more": False, "items": []})
        api.k8s.nodes.assert_called_once_with(limit=2)
        api.k8s.pods.assert_called_once_with(namespace=None, selector=None, node=None, limit=6)
        api.k8s.events.assert_called_once_with(namespace=None, object_name=None, warnings_only=False, limit=501)

    def test_a_call_without_a_limit_gets_the_limit_of_the_profile(self) -> None:
        api = no_nodes()
        api.k8s.nodes.return_value = [K8sNode.from_raw({"metadata": {"name": n}}) for n in ("a", "b", "c")]
        api.k8s.pods.return_value = api.k8s.events.return_value = api.k8s.list.return_value = []
        api.k8s.logs.return_value = ""
        strict = dataclasses.replace(READ, max_items=2, max_lines=3, max_entries=4)
        read = ReadTools(api, strict)
        found = read.k8s_nodes()
        self.assertEqual((found["more"], [n["name"] for n in found["items"]]), (True, ["a", "b"]))
        read.k8s_pods()
        read.k8s_events()
        read.k8s_list("Pod")
        read.k8s_logs("ns", "p")
        api.k8s.nodes.assert_called_once_with(limit=3)
        api.k8s.pods.assert_called_once_with(namespace=None, selector=None, node=None, limit=3)
        api.k8s.events.assert_called_once_with(namespace=None, object_name=None, warnings_only=False, limit=3)
        self.assertEqual(api.k8s.list.call_args.kwargs["limit"], 3)
        self.assertEqual(api.k8s.logs.call_args.kwargs["tail"], 3)

    def test_max_items_out_of_range_is_refused(self) -> None:
        api = no_nodes()
        for tool in (ReadTools(api, READ).k8s_nodes, ReadTools(api, READ).k8s_pods, ReadTools(api, READ).k8s_events):
            with self.assertRaisesRegex(ToolError, "max_items must be from 1 to 500"):
                tool(max_items=501)
        self.assertEqual(api.k8s.mock_calls, [])


class RedactTest(unittest.TestCase):
    def test_env_values_in_pods_and_templates(self) -> None:
        env = [{"name": "A", "value": "secret"}, {"name": "B", "valueFrom": {"secretKeyRef": {"name": "s"}}}]
        removed = [{"name": "A", "value": REMOVED}, {"name": "B", "valueFrom": {"secretKeyRef": {"name": "s"}}}]
        pod = {"kind": "Pod", "spec": {"containers": [{"env": env}], "initContainers": [{"env": env}]}}
        cron = {
            "kind": "CronJob",
            "spec": {"jobTemplate": {"spec": {"template": {"spec": {"containers": [{"env": env}]}}}}},
        }
        self.assertEqual(redact(pod)["spec"]["containers"][0]["env"], removed)
        self.assertEqual(redact(pod)["spec"]["initContainers"][0]["env"], removed)
        self.assertEqual(
            redact(cron)["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["env"], removed
        )
        self.assertEqual(env[0]["value"], "secret")  # the object of the caller does not change

    def test_config_map_data_and_last_applied(self) -> None:
        cm = {
            "kind": "ConfigMap",
            "metadata": {"annotations": {"kubectl.kubernetes.io/last-applied-configuration": "{}", "a": "b"}},
            "data": {"b": "2", "a": "1"},
            "binaryData": {"c": "AA=="},
        }
        out = redact(cm)
        self.assertEqual((out["data"], out["binaryData"]), ({"keys": ["a", "b"]}, {"keys": ["c"]}))
        self.assertEqual(out["metadata"]["annotations"], {"a": "b"})

    def test_objects_without_the_fields(self) -> None:
        self.assertEqual(
            redact({"kind": "Node", "metadata": {"annotations": None}}),
            {"kind": "Node", "metadata": {"annotations": None}},
        )


class SiteToolTest(SiteTestCase):
    """The tools against the fake site: the exact commands, node_file, and the audit line."""

    def tools(self) -> tuple[ReadTools, K8sWriteTools]:
        ci = mock.Mock()
        ci.build_log_lines.side_effect = no_lines
        return ReadTools(self.t, READ, ci=ci), K8sWriteTools(self.t, WRITE)

    def test_each_read_tool_sends_exact_commands(self) -> None:
        read, _ = self.tools()
        for name in sorted(READ_NAMES):
            with self.subTest(tool=name):
                self.log.write_text("")
                self.api.calls.clear()
                getattr(read, name)(**BASE_ARGS[name])
                self.assertEqual(self.remote_argv(), COMMANDS[name])
                calls = [c for c in self.api_calls() if not discovery(c[1])]
                self.assertEqual(calls, API_CALLS.get(name, []))

    def test_node_file_reads_without_sudo(self) -> None:
        read, _ = self.tools()
        self.assertEqual(
            read.node_file("w1", "/etc/hostname"),
            {"exists": True, "truncated": False, "content": "the text of /etc/hostname"},
        )
        self.assertEqual(read.node_file("w1", "/etc/missing"), {"exists": False})
        big = read.node_file("w1", "/var/log/big")
        self.assertEqual((big["truncated"], len(big["content"])), (True, 65536))
        with self.assertRaisesRegex(ToolError, "w1: /var/log/root-only: the node refuses: permission denied"):
            read.node_file("w1", "/var/log/root-only")
        self.assertTrue(all(argv[0] == "head" for argv in self.remote_argv()))

    def test_k8s_get_removes_the_values(self) -> None:
        read, _ = self.tools()
        found = read.k8s_get("ConfigMap", "cm", "ns")
        assert found is not None
        self.assertEqual(found["data"], {"keys": ["mode", "password"]})
        self.assertNotIn("kubectl.kubernetes.io/last-applied-configuration", found["metadata"]["annotations"])

    def test_each_call_writes_an_audit_line(self) -> None:
        with self.assertLogs("ktest_mcp"):
            server = build("read", PROFILES["read"], self.t)
        with self.assertLogs("ktest_mcp") as logs:
            call(server, "node_file", {"node": "w1", "path": "/etc/hostname"})
        self.assertRegex(
            logs.output[-1],
            r'call node_file \{"node": "w1", "path": "/etc/hostname"\} profile=read ok size=\d+',
        )
        with self.assertLogs("ktest_mcp") as logs, self.assertRaises(ToolError):
            call(server, "node_file", {"node": "w1", "path": "/etc/shadow" + "x" * 300})
        self.assertIn("profile=read error size=0", logs.output[-1])
        self.assertLess(len(logs.output[-1]), 300)


class HostileInputTest(SiteTestCase):
    """Each tool gets each HOSTILE value in each parameter, through the MCP server. A tool refuses the
    value, or the value goes to a node only inside one argument of an exact command. No tool sends a
    shell command."""

    def test_hostile_values_in_each_parameter(self) -> None:
        ci = mock.Mock()
        ci.build_log_lines.side_effect = no_lines
        with self.assertLogs("ktest_mcp"):
            server = build("k8s-write", PROFILES["k8s-write"], self.t, ci)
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
            if value in " ".join(argv):
                self.assertTrue(any(value in word for word in argv), where)
                reached += 1
        if name in READ_NAMES:
            self.assertEqual({m for m, _ in self.api_calls()} - {"GET"}, set(), name)
        return reached

    def test_a_value_of_a_wrong_form_goes_to_the_agent(self) -> None:
        with self.assertRaisesRegex(ToolError, "not a systemd unit name"):
            ReadTools(self.t, READ).node_journal("w1", units=["kubelet; id"])
        self.assertEqual(self.commands(), [])


class SignatureTest(unittest.TestCase):
    def test_kind_is_closed(self) -> None:
        for fn in (ReadTools.k8s_get, ReadTools.k8s_list):
            self.assertIn("Literal", str(inspect.signature(fn).parameters["kind"].annotation))


if __name__ == "__main__":
    unittest.main()
