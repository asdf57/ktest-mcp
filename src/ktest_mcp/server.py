"""An MCP server that gives an agent tools on a site. It uses the public API of ktest-api.

    ktest-mcp --inventory hosts.yaml [--profile read|k8s-write] [--http HOST:PORT]

The server talks MCP over stdio, or with --http over the streamable HTTP transport (path /mcp). Over
HTTP, --token-file gives a bearer token that each request must send. A host that is not loopback needs
the token. The server refuses a request whose Host or Origin header names a host that is not the bind
host, a localhost form, or an --allowed-host: a web page in a browser cannot call it (DNS rebinding).

A profile is a fixed set of tool classes (PROFILES). The profile "read" (the default) offers the tools
of ReadTools, and its Kubernetes client is read-only (read_only=True). The profile "k8s-write" also
offers the tools of K8sWriteTools. The server is the limit. Give the agent only these tools: no shell,
no file tools, no web.
- Each tool runs fixed commands. A value of the agent goes to a node only as one argument of an exact
  command (a list), never through a shell.
- The tools take names and literal text, not regular expressions. ktest-api checks the form of each
  value (a unit, a time, a package name) before it sends it.
- node_file reads as the SSH user, without sudo, only under FILE_DIRS. It refuses STREAM_FILES and the
  exclude_files of the profile. A root SSH user can read each other file.
- k8s_get and k8s_list read only the kinds of ReadKind, and remove the values of env variables, the
  data of ConfigMaps and the last-applied annotation.
- Each tool limits the size of its answer.
Each call of a tool goes to stderr: the tool, the arguments, the profile and the size of the answer.
"""

import argparse
import hmac
import ipaddress
import collections
import copy
import dataclasses
import fnmatch
import json
import logging
import os
import posixpath
import re
import time
from collections.abc import Callable
from typing import Any, Literal, ParamSpec, TypeVar, override

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, ToolAnnotations
import anyio
import uvicorn
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from ktest_api import Error, Event, JSONError, Node, Platform, RestartKind, Table, concourse

log = logging.getLogger("ktest_mcp")

P = ParamSpec("P")
R = TypeVar("R")

# node_file reads only under these directories, and never a file that matches STREAM_FILES or the
# exclude_files of the profile. fnmatch: "*" also matches "/". The check is on the path that the agent
# gives. The read runs as the SSH user without sudo: the permissions of that user are the other limit.
FILE_DIRS = ("/etc/", "/proc/", "/sys/", "/var/log/")
# Files that do not end, or that hold kernel data: a read can block or show memory.
STREAM_FILES = [
    "/proc/kmsg",
    "/proc/*/environ",
    "/proc/*/mem",
    "/sys/kernel/tracing",
    "/sys/kernel/tracing/*",
    "/sys/kernel/debug",
    "/sys/kernel/debug/*",
]
FILE_LIMIT = 65536  # bytes of a file in one answer
FILE_TIMEOUT = 10  # seconds for one read of node_file: a FIFO does not end

# The kinds that k8s_get and k8s_list read, and their apiVersion. There is no Secret.
ReadKind = Literal[
    "Pod",
    "Node",
    "Namespace",
    "Deployment",
    "DaemonSet",
    "StatefulSet",
    "ReplicaSet",
    "Service",
    "Endpoints",
    "Event",
    "ConfigMap",
    "Job",
    "CronJob",
    "PersistentVolume",
    "PersistentVolumeClaim",
    "StorageClass",
    "Ingress",
    "NetworkPolicy",
    "ServiceAccount",
    "Lease",
    "CustomResourceDefinition",
]
API_VERSIONS: dict[str, str] = {
    "Pod": "v1",
    "Node": "v1",
    "Namespace": "v1",
    "Service": "v1",
    "Endpoints": "v1",
    "Event": "v1",
    "ConfigMap": "v1",
    "PersistentVolume": "v1",
    "PersistentVolumeClaim": "v1",
    "ServiceAccount": "v1",
    "Deployment": "apps/v1",
    "DaemonSet": "apps/v1",
    "StatefulSet": "apps/v1",
    "ReplicaSet": "apps/v1",
    "Job": "batch/v1",
    "CronJob": "batch/v1",
    "StorageClass": "storage.k8s.io/v1",
    "Ingress": "networking.k8s.io/v1",
    "NetworkPolicy": "networking.k8s.io/v1",
    "Lease": "coordination.k8s.io/v1",
    "CustomResourceDefinition": "apiextensions.k8s.io/v1",
}
LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"
REMOVED = "<removed>"

# The write tools do not change the objects in these namespaces.
PROTECTED_NAMESPACES = {"kube-system", "kube-public", "kube-node-lease"}
ScaleTarget = Literal["Deployment", "StatefulSet"]  # the kinds that k8s_scale changes
MAX_REPLICAS = 10

TEXT_LIMIT = 200  # characters of a literal search text

# The largest limits that an agent can ask for.
MAX_ENTRIES = 1000
MAX_LINES = 2000
MAX_LOG_BYTES = 200_000_000  # ci_build_log stops reading a build log after this many bytes
MAX_ITEMS = 500


# The certificates of a kubeadm cluster.
CERTIFICATES = [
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
    "/var/lib/kubelet/pki/kubelet.crt",
]

# Filesystems that node_filesystems leaves out unless pseudo=true: they use no disk.
PSEUDO_FILESYSTEMS = {"tmpfs", "devtmpfs", "overlay", "squashfs", "nsfs", "efivarfs"}

PRESSURE = ("cpu", "memory", "io")


def ask(fn: Callable[P, R], *args: P.args, **kwargs: P.kwargs) -> R:
    """Call a ktest-api method for a tool.

    Returns:
        The result of fn, as fn returns it.

    Raises:
        ToolError: fn raises a ktest_api.Error. The agent gets its message. Other exceptions of fn
            pass through unchanged."""
    try:
        return fn(*args, **kwargs)
    except Error as e:
        raise ToolError(str(e)) from e


def parse_meminfo(node: str, text: str) -> dict[str, int]:
    """Read /proc/meminfo: "Name:   1234 kB" lines.

    Returns:
        The values in MiB, by name. An empty text gives {}.

    Raises:
        JSONError: a line has no colon, or its value is not a number."""
    found: dict[str, int] = {}
    for line in text.splitlines():
        name, sep, value = line.partition(":")
        words = value.split()
        if not sep or not words or not words[0].isdigit():
            raise JSONError(f"{node}: /proc/meminfo: a line of a wrong form: {line[:100]!r}")
        found[name.strip()] = int(words[0]) // 1024
    return found


def parse_loadavg(node: str, text: str) -> dict[str, str]:
    """Read /proc/loadavg: "0.10 0.20 0.30 1/234 5678".

    Returns:
        The load of 1, 5 and 15 minutes, and the running and the total count of tasks.

    Raises:
        JSONError: the text has fewer than 4 fields."""
    words = text.split()
    if len(words) < 4:
        raise JSONError(f"{node}: /proc/loadavg: a wrong form: {text[:100]!r}")
    return {"1m": words[0], "5m": words[1], "15m": words[2], "running/total": words[3]}


def as_dicts(items: list[Any]) -> list[dict[str, Any]]:
    """Convert dataclass objects to dicts.

    Returns:
        One dict for each item, in the same order.

    Raises:
        Nothing."""
    return [dataclasses.asdict(i) for i in items]


def at_most(limit: int, value: int, what: str) -> int:
    """Check that a limit of the agent is from 1 to limit.

    Returns:
        The value, unchanged.

    Raises:
        ToolError: the value is less than 1 or more than limit."""
    if not 1 <= value <= limit:
        raise ToolError(f"{what} must be from 1 to {limit}")
    return value


def file_refusal(path: str, exclude_files: tuple[str, ...]) -> str | None:
    """Tell why node_file does not read the path.

    Returns:
        The reason as text, or None if node_file reads the path.

    Raises:
        Nothing."""
    if not path.startswith("/") or posixpath.normpath(path) != path:
        return "give an absolute path without '.', '..' or '//'"
    if not path.startswith(FILE_DIRS):
        return f"node_file reads only under {', '.join(FILE_DIRS)}"
    if any(fnmatch.fnmatchcase(path.lower(), p) for p in exclude_files):
        return "the profile of the server excludes the file"
    if any(fnmatch.fnmatchcase(path, p) for p in STREAM_FILES):
        return "the file does not end, or it holds kernel data"
    return None


def api_version(kind: str) -> str:
    """Get the apiVersion of a kind that k8s_get and k8s_list read.

    Returns:
        The apiVersion, for example "apps/v1".

    Raises:
        ToolError: the kind is not in ReadKind (for example Secret)."""
    found = API_VERSIONS.get(kind)
    if found is None:
        raise ToolError(f"the tools do not read the kind {kind}; the kinds: {', '.join(API_VERSIONS)}")
    return found


def redact(obj: dict[str, Any]) -> dict[str, Any]:
    """Remove the values that can hold a secret from a Kubernetes object: the value of each env
    variable (also in pod templates), the data of a ConfigMap (the keys stay), and the annotation
    kubectl.kubernetes.io/last-applied-configuration.

    Returns:
        A copy of the object. The object of the caller does not change.

    Raises:
        Nothing."""
    found = copy.deepcopy(obj)
    remove_env_values(found)
    annotations = (found.get("metadata") or {}).get("annotations")
    if isinstance(annotations, dict):
        annotations.pop(LAST_APPLIED, None)
    if found.get("kind") == "ConfigMap":
        for key in ("data", "binaryData"):
            if isinstance(found.get(key), dict):
                found[key] = {"keys": sorted(found[key])}
    return found


def remove_env_values(value: Any) -> None:
    """Replace the value of each env variable in value with REMOVED: each "value" in a list under the
    key "env". It changes value in place. Returns nothing. Raises nothing."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "env" and isinstance(item, list):
                for var in item:
                    if isinstance(var, dict) and "value" in var:
                        var["value"] = REMOVED
            else:
                remove_env_values(item)
    elif isinstance(value, list):
        for item in value:
            remove_env_values(item)


def unprotected(namespace: str) -> str:
    """Check that a write tool may change an object in the namespace.

    Returns:
        The namespace, unchanged.

    Raises:
        ToolError: the namespace is in PROTECTED_NAMESPACES."""
    if namespace in PROTECTED_NAMESPACES:
        raise ToolError(f"the write tools do not change objects in {namespace}")
    return namespace


class ReadTools:
    """The tools that only read. Each public method is a tool, and the server always offers it."""

    def __init__(
        self, api: Platform, ci: concourse.Concourse | None = None, exclude_files: tuple[str, ...] = ()
    ) -> None:
        """Keep the Platform, the Concourse for ci_build_log (None: the server has no CI tool), and the
        globs of the files that node_file refuses. Raises nothing."""
        self.api = api
        self.ci = ci  # None: the server has no CI tool
        self.exclude_files = exclude_files

    def _node(self, name: str) -> Node:
        """Returns the node with this name or address. Raises ToolError if the site has no such node."""
        node = ask(self.api.node, name)
        if node is None:
            raise ToolError(f"no node {name!r}; nodes: {[n.name for n in self.api.nodes]}")
        return node

    def nodes(self) -> list[dict[str, Any]]:
        """The nodes of the site: the name to give the other tools, the address, the inventory groups,
        and if the node is in the cluster.

        Returns:
            One row for each node of the inventory.

        Raises:
            Nothing."""
        return [
            {"name": n.name, "address": n.address, "groups": n.inventory.groups, "in_cluster": n.in_cluster}
            for n in self.api.nodes
        ]

    def node_journal(
        self,
        node: str,
        units: list[str] | None = None,
        text: str | None = None,
        boot: int | None = 0,
        since: str | None = None,
        until: str | None = None,
        priority: str | None = None,
        kernel: bool = False,
        max_entries: int = 200,
    ) -> dict[str, Any]:
        """The journal entries of a node. boot: 0 is the current boot, -1 the previous, null all boots.
        since/until: a journalctl time ("-10m", "2026-12-15 10:00:00"). text: only the entries whose
        message contains this text (literal, case-sensitive, at most 200 characters). priority: for
        example "err" or "0..3". kernel=true gives the kernel messages (as dmesg). t is the seconds
        since the boot.

        Returns:
            matched (the count of entries that match) and the entries. The entries are empty if nothing
            matches or the boot is not in the journal.

        Raises:
            ToolError: the node is not in the site; text has a wrong length; max_entries is not from 1 to
                1000; a unit, a priority or a time has a wrong form. A failure of ktest-api (SSH, a command,
                the API, the time) also gives a ToolError with its message."""
        if text is not None and not 1 <= len(text) <= TEXT_LIMIT:
            raise ToolError(f"text must have 1 to {TEXT_LIMIT} characters")
        j = ask(
            self._node(node).journal.entries,
            units=units,
            grep=re.escape(text) if text else None,
            boot=boot,
            since=since,
            until=until,
            priority=priority,
            kernel=kernel,
            max_entries=at_most(MAX_ENTRIES, max_entries, "max_entries"),
        )
        return {"matched": j.matched, "entries": as_dicts(j.entries)}

    def node_file(self, node: str, path: str) -> dict[str, Any]:
        """The content of a file on a node under /etc, /proc, /sys or /var/log. A sysctl is also a file.
        The tool reads as the SSH user, without sudo. It refuses the files that the profile of the server
        excludes (keys, kubeconfigs, /etc/shadow, ...) and files that do not end (/proc/kmsg, ...). The answer has at
        most 65536 bytes: truncated tells if the file is longer.

        Returns:
            exists=false if the file does not exist. Else exists=true, truncated and the content.

        Raises:
            ToolError: the node is not in the site; the tool refuses the path; the node refuses the
                read (permission denied); the path is not a file that head can read. A failure of
                ktest-api (SSH, the time) also gives a ToolError with its message."""
        why = file_refusal(path, self.exclude_files)
        if why:
            raise ToolError(f"{path}: {why}")
        n = self._node(node)
        cmd = ["head", "-c", str(FILE_LIMIT + 1), "--", path]
        res = ask(n.run, cmd, sudo=False, check=False, timeout=FILE_TIMEOUT)
        if res.rc != 0:
            if "No such file or directory" in res.stderr:
                return {"exists": False}
            if "Permission denied" in res.stderr:
                raise ToolError(f"{n.name}: {path}: the node refuses: permission denied")
            raise ToolError(f"{n.name}: {path}: head exited {res.rc}: {res.stderr.strip()[:500] or 'no output'}")
        data = res.stdout.encode()
        return {
            "exists": True,
            "truncated": len(data) > FILE_LIMIT,
            "content": data[:FILE_LIMIT].decode(errors="ignore"),
        }

    def node_processes(self, node: str, name: str = "") -> list[dict[str, Any]]:
        """The processes on a node whose command name contains name (literal; empty: all). Each has
        its state as the STAT column of ps (R, S, D, Z, ...), its age in seconds and its command line.

        Returns:
            The processes. The list is empty if no process matches.

        Raises:
            ToolError: the node is not in the site; name has more than 200 characters. A failure of ktest-api
                (SSH, a command, the API, the time) also gives a ToolError with its message."""
        if len(name) > TEXT_LIMIT:
            raise ToolError(f"name must have at most {TEXT_LIMIT} characters")
        return as_dicts(ask(self._node(node).processes, re.escape(name)))

    def node_packages(self, node: str, pattern: str = "*") -> list[dict[str, Any]]:
        """The dpkg packages on a node whose names match pattern: a package name with the glob
        characters *, ? and [...], for example "kube*".

        Returns:
            The packages. The list is empty if none matches.

        Raises:
            ToolError: the node is not in the site; the pattern has a wrong form. A failure of ktest-api (SSH,
                a command, the API, the time) also gives a ToolError with its message."""
        return as_dicts(ask(self._node(node).dpkg.packages, pattern))

    def node_kernel_problems(self, node: str, boot: int | None = 0, max_entries: int = 200) -> dict[str, Any]:
        """A short form for common kernel problems: hung tasks, OOM kills, Oops and BUG, lockups,
        segfaults, disk I/O errors, a full conntrack table. boot: 0 is the current boot, -1 the previous,
        null all boots. For other messages, or the messages around one, use node_journal with kernel=true
        and since/until.

        Returns:
            matched (the count of entries that match) and the entries. The entries are empty if there
            is no problem.

        Raises:
            ToolError: the node is not in the site; max_entries is not from 1 to 1000. A failure of ktest-api
                (SSH, a command, the API, the time) also gives a ToolError with its message."""
        j = ask(
            self._node(node).journal.kernel_problems,
            boot=boot,
            max_entries=at_most(MAX_ENTRIES, max_entries, "max_entries"),
        )
        return {"matched": j.matched, "entries": as_dicts(j.entries)}

    def node_journal_boots(self, node: str) -> list[dict[str, Any]]:
        """The boots in the journal of a node, oldest first. index is the boot for node_journal. The
        times of the first and last entry are Unix seconds; the last entry before a crash is the last
        sign of life.

        Returns:
            The boots.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        return as_dicts(ask(self._node(node).journal.boots))

    def node_resources(self, node: str) -> dict[str, Any]:
        """The memory (in MiB), the load average and the pressure (PSI) of a node. The pressure is the
        text of /proc/pressure/<x>, or null if the kernel has no PSI.

        Returns:
            memory_mib, load, cpus_online and pressure. A memory value is null if /proc/meminfo does
            not have it.

        Raises:
            ToolError: the node is not in the site, or /proc/meminfo or /proc/loadavg has a wrong form. A
                failure of ktest-api (SSH, a command, the API, the time) also gives a ToolError with its
                message."""
        n = self._node(node)
        mem = ask(parse_meminfo, n.name, ask(n.file, "/proc/meminfo") or "")
        load = ask(parse_loadavg, n.name, ask(n.file, "/proc/loadavg") or "")
        keys = ("MemTotal", "MemAvailable", "Cached", "SwapTotal", "SwapFree")
        return {
            "memory_mib": {k: mem.get(k) for k in keys},
            "load": load,
            "cpus_online": (ask(n.file, "/sys/devices/system/cpu/online") or "").strip(),
            "pressure": {x: ask(n.file, f"/proc/pressure/{x}") for x in PRESSURE},
        }

    def node_filesystems(self, node: str, pseudo: bool = False) -> list[dict[str, Any]]:
        """The mounted filesystems of a node with their size, use and inodes, in bytes. all=false leaves
        out tmpfs, overlay and the other filesystems that use no disk; pseudo=true keeps them.

        Returns:
            One row for each mount, with used_percent (0 if the size is 0).

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        found = ask(self._node(node).filesystems)
        return [
            dict(dataclasses.asdict(f), used_percent=round(100 * f.used / f.size) if f.size else 0)
            for f in found
            if pseudo or f.kind not in PSEUDO_FILESYSTEMS
        ]

    def node_certificates(self, node: str) -> list[dict[str, Any]]:
        """The Kubernetes certificates of a node (the kubeadm paths) with their end date and the days
        that are left. A path that does not exist on the node is not in the list.

        Returns:
            The certificates. The list is empty if the node has none of the paths.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        n = self._node(node)
        now = time.time()
        found = []
        for path in CERTIFICATES:
            cert = ask(n.certificate, path)
            if cert is not None:
                found.append(dict(dataclasses.asdict(cert), days_left=int((cert.not_after - now) / 86400)))
        return found

    def node_iptables(
        self, node: str, table: Table = "filter", chain: str | None = None, max_rules: int = 200
    ) -> dict[str, Any]:
        """The IPv4 iptables rules of a node. table: filter, nat, mangle, raw or security. Without chain: each chain
        and its number of rules. With chain: the first max_rules rules of that chain.

        Returns:
            Without chain: the count of rules and the count for each chain. With chain: rules_total
            and the first max_rules rules.

        Raises:
            ToolError: the node is not in the site; max_rules is not from 1 to 500; the table has no
                such chain. A failure of ktest-api (SSH, a command, the API, the time) also gives a ToolError
                with its message."""
        at_most(MAX_ITEMS, max_rules, "max_rules")
        chains = ask(self._node(node).netns.iptables, table)
        if chain is None:
            return {
                "table": table,
                "rules": sum(map(len, chains.values())),
                "chains": {c: len(r) for c, r in chains.items()},
            }
        if chain not in chains:
            raise ToolError(f"{node}: table {table} has no chain {chain}")
        rules = chains[chain]
        return {"table": table, "chain": chain, "rules_total": len(rules), "rules": rules[:max_rules]}

    def node_containers(self, node: str, state: str | None = None) -> list[dict[str, Any]]:
        """The containers of the container runtime on a node, also the exited ones, oldest first.
        state: created, running, exited or unknown. It works also when the API server is down.

        Returns:
            The containers. The list is empty if none matches.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        return as_dicts(ask(self._node(node).cri.containers, state=state))

    def node_interfaces(self, node: str) -> list[dict[str, Any]]:
        """The network interfaces of a node: the name, the kind, the MTU, up or down, the addresses.

        Returns:
            The interfaces.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        return as_dicts(ask(self._node(node).netns.interfaces))

    def node_units(self, node: str) -> list[dict[str, Any]]:
        """The systemd units that started in the current boot of a node, in the order of their start,
        with their state, result and restarts. The times are seconds since the boot.

        Returns:
            The units.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        return as_dicts(ask(self._node(node).systemd.unit_timeline))

    def k8s_get(self, kind: ReadKind, name: str, namespace: str | None = None) -> dict[str, Any] | None:
        """One Kubernetes object of a kind in the list (no Secrets). The values of env variables, the data of
        a ConfigMap (the keys stay) and the last-applied annotation are removed.

        Returns:
            The object, or null if it does not exist.

        Raises:
            ToolError: the kind is not in the list; a name has a wrong form; the API does not know the
                kind or refuses the call. A failure of ktest-api (the API, the time) also gives a
                ToolError with its message."""
        found = ask(self.api.k8s.get, api_version(kind), kind, name, namespace)
        return redact(found) if found is not None else None

    def k8s_list(
        self,
        kind: ReadKind,
        namespace: str | None = None,
        all_namespaces: bool = False,
        label_selector: str | None = None,
        field_selector: str | None = None,
        max_items: int = 100,
    ) -> dict[str, Any]:
        """The Kubernetes objects of a kind in the list (no Secrets), in one namespace or in all namespaces:
        the first max_items, and the total. The values are removed as in k8s_get.

        Returns:
            total and the first max_items items. The items are empty if none matches.

        Raises:
            ToolError: the kind is not in the list; max_items is not from 1 to 500; the API does not
                know the kind or refuses the call. A failure of ktest-api (the API, the time) also gives
                a ToolError with its message."""
        limit = at_most(MAX_ITEMS, max_items, "max_items")
        found = ask(
            self.api.k8s.list,
            api_version(kind),
            kind,
            namespace=namespace,
            all_namespaces=all_namespaces,
            label_selector=label_selector,
            field_selector=field_selector,
        )
        return {"total": len(found), "items": [redact(i) for i in found[:limit]]}

    def k8s_logs(
        self, namespace: str, pod: str, container: str | None = None, tail: int = 200, previous: bool = False
    ) -> str | None:
        """The log of a container of a pod. previous=true gives the log of the container before its last
        restart.

        Returns:
            The log, or null if the pod or the container does not exist, or (previous=true) if the
            container has no earlier run.

        Raises:
            ToolError: tail is not from 1 to 2000; a name has a wrong form; the API refuses the call. A
                failure of ktest-api (SSH, a command, the API, the time) also gives a ToolError with its
                message."""
        tail = at_most(MAX_LINES, tail, "tail")
        return ask(self.api.k8s.logs, namespace, pod, container=container, tail=tail, previous=previous)

    def k8s_events(
        self, namespace: str | None = None, object_name: str | None = None, warnings_only: bool = False
    ) -> list[dict[str, Any]]:
        """The Kubernetes events, oldest first: the reason why a pod does not start, is killed or
        restarts. namespace: null for all namespaces. object_name: only the events of that object.

        Returns:
            The events. The list is empty if none matches.

        Raises:
            ToolError: a name has a wrong form; the API refuses the call. A failure of ktest-api (SSH, a
                command, the API, the time) also gives a ToolError with its message."""
        events = ask(self.api.k8s.events, namespace=namespace, object_name=object_name, warnings_only=warnings_only)
        return [event_row(e) for e in events]

    def k8s_nodes(self) -> list[dict[str, Any]]:
        """The nodes as the API sees them: the conditions (Ready, MemoryPressure, DiskPressure, ...),
        the taints, if they are cordoned, the allocatable resources and the versions.

        Returns:
            One row for each Node object.

        Raises:
            ToolError: the API refuses the call. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        return [node_row(n) for n in ask(self.api.k8s.list, "v1", "Node")]

    def k8s_pods(
        self, namespace: str | None = None, selector: str | None = None, node: str | None = None
    ) -> list[dict[str, Any]]:
        """The pods, with the state as the STATUS column of kubectl, ready, restarts and the node.

        Returns:
            The pods. The list is empty if none matches.

        Raises:
            ToolError: a namespace, a selector or a node name has a wrong form; the API refuses the
                call. A failure of ktest-api (SSH, a command, the API, the time) also gives a ToolError with
                its message."""
        pods = ask(self.api.k8s.pods, namespace=namespace, selector=selector, node=node)
        return [{k: v for k, v in dataclasses.asdict(p).items() if k != "raw"} for p in pods]

    def ci_build_log(
        self,
        pipeline: str,
        job: str,
        build_number: int,
        attempt: int = 0,
        lines: int = 200,
        start: int | None = None,
        match: str | None = None,
    ) -> dict[str, Any]:
        """The log of a Concourse build of a job (build_number as in the UI), without color codes. attempt 0
        is the build itself; attempt N is its Nth rerun (build.N in the Concourse UI).
        - start=None: the last `lines` lines. start=K: `lines` lines from line K (1 is the first line);
          the tool stops reading there, so this is quick for a large log.
        - match: only the lines that contain this text (plain text, not a pattern). Each line then starts
          with its line number.
        The tool reads at most 200 MB of a log; "truncated" is then true. "read" is the number of lines read.

        Returns:
            found=false if the build does not exist. Else found=true, read, truncated and the log.

        Raises:
            ToolError: the server has no Concourse; lines is not from 1 to 2000; start is less than 1;
                Concourse refuses the call or the log stream breaks. A failure of ktest-api (SSH, a command,
                the API, the time) also gives a ToolError with its message."""
        if self.ci is None:
            raise ToolError("the server has no Concourse")
        lines = at_most(MAX_LINES, lines, "lines")
        if start is not None and start < 1:
            raise ToolError("start must be 1 or more")
        found = ask(self.ci.build_log_lines, pipeline, job, build=build_number, attempt=attempt)
        if found is None:
            return {"found": False}
        kept: collections.deque[str] = collections.deque(maxlen=lines if start is None else None)
        size, number, truncated = 0, 0, False
        try:
            for number, line in enumerate(found, 1):
                size += len(line) + 1
                if size > MAX_LOG_BYTES:
                    truncated = True
                    break
                if start is not None and number < start:
                    continue
                line = ANSI.sub("", line).replace("\r", "")
                if match is not None:
                    if match not in line:
                        continue
                    line = f"{number}: {line}"
                kept.append(line)
                if start is not None and len(kept) == lines:
                    break
        except Error as e:
            raise ToolError(str(e)) from e
        finally:
            found.close()  # stop the download
        return {"found": True, "read": number, "truncated": truncated, "log": "\n".join(kept)}


ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")  # a color or cursor code in a terminal log


def event_row(e: Event) -> dict[str, Any]:
    """Get the fields of an event that tell what happened.

    Returns:
        The time, the type, the reason, the object, the message and the count.

    Raises:
        Nothing."""
    return {
        "time": e.time,
        "type": e.type,
        "reason": e.reason,
        "object": f"{e.kind}/{e.namespace}/{e.name}",
        "message": e.message,
        "count": e.count,
    }


def node_row(n: dict[str, Any]) -> dict[str, Any]:
    """Get the fields of a Node object that tell its health.

    Returns:
        The name, the conditions, unschedulable, the taints, allocatable and the versions. A missing
        field gives "", [] or {}.

    Raises:
        Nothing."""
    status, spec = n.get("status") or {}, n.get("spec") or {}
    info = status.get("nodeInfo") or {}
    return {
        "name": (n.get("metadata") or {}).get("name") or "",
        "conditions": [
            {k: c.get(k) or "" for k in ("type", "status", "reason", "lastTransitionTime")}
            for c in status.get("conditions") or []
        ],
        "unschedulable": spec.get("unschedulable") is True,
        "taints": [{k: t.get(k) or "" for k in ("key", "value", "effect")} for t in spec.get("taints") or []],
        "allocatable": dict(status.get("allocatable") or {}),
        "kubelet": info.get("kubeletVersion") or "",
        "kernel": info.get("kernelVersion") or "",
        "os": info.get("osImage") or "",
        "runtime": info.get("containerRuntimeVersion") or "",
    }


INSTRUCTIONS = """Read-only tools for the nodes and the Kubernetes cluster of a site. Start with nodes.
- Services, their state and their start order: node_units (the times are seconds since the boot).
- Processes, their state and command line: node_processes.
- Logs: node_journal for systemd units, kernel=true for the kernel (dmesg), boot=-1 for the boot before;
  k8s_logs for a pod, previous=true for the container before a restart.
- First checks: k8s_nodes and k8s_events for the cluster; node_kernel_problems, node_journal_boots, node_resources,
  node_filesystems and node_certificates for a node. Times are Unix seconds unless a tool tells else.
- Network: node_interfaces, node_iptables. Containers without the API: node_containers.
- Objects: k8s_pods, k8s_get, k8s_list (a fixed list of kinds, no Secrets; env values and ConfigMap data are
  removed). Files and sysctls: node_file (under /etc, /proc, /sys, /var/log), if the server offers it.
- CI: ci_build_log gives the log of a Concourse build, if the server has a Concourse.
- A tool that changes the site exists only in the profile k8s-write, for example k8s_rollout_restart.
  Use it only when the user asks for that change."""


class K8sWriteTools:
    """The tools that change Kubernetes objects. Each public method is a tool. The server offers them only
    in the profile k8s-write. A write tool does one narrow change. The tools do not change objects in
    PROTECTED_NAMESPACES."""

    def __init__(self, api: Platform) -> None:
        """Keep the Platform. Raises nothing."""
        self.api = api

    def k8s_rollout_restart(self, kind: RestartKind, name: str, namespace: str) -> dict[str, str]:
        """Restart the pods of a Deployment, StatefulSet or DaemonSet, as `kubectl rollout restart`
        does: the controller replaces each pod in turn. A restart has no undo. The tool does not restart
        objects in kube-system, kube-public and kube-node-lease.

        Returns:
            The restarted object as kind/namespace/name.

        Raises:
            ToolError: the namespace is protected; the object does not exist; a name has a wrong form;
                the API refuses the call. A failure of ktest-api (the API, the time) also gives a
                ToolError with its message."""
        ask(self.api.k8s.rollout_restart, kind, name, unprotected(namespace))
        return {"restarted": f"{kind}/{namespace}/{name}"}

    def k8s_scale(self, kind: ScaleTarget, name: str, namespace: str, replicas: int) -> dict[str, Any]:
        """Set the replicas of a Deployment or a StatefulSet: 0 to 10. The tool does not scale objects in
        kube-system, kube-public and kube-node-lease.

        Returns:
            The object as kind/namespace/name, and the new replicas.

        Raises:
            ToolError: the namespace is protected; replicas is not from 0 to 10; the object does not
                exist; a name has a wrong form; the API refuses the call. A failure of ktest-api (the
                API, the time) also gives a ToolError with its message."""
        if kind not in ("Deployment", "StatefulSet"):
            raise ToolError(f"k8s_scale changes a Deployment or a StatefulSet, not {kind}")
        if not 0 <= replicas <= MAX_REPLICAS:
            raise ToolError(f"replicas must be from 0 to {MAX_REPLICAS}")
        ask(self.api.k8s.scale, kind, name, unprotected(namespace), replicas)
        return {"scaled": f"{kind}/{namespace}/{name}", "replicas": replicas}

    def k8s_cordon(self, node: str) -> dict[str, str]:
        """Stop new pods on a node (kubectl cordon). The pods on the node stay. node is the name of the
        Node object.

        Returns:
            The node.

        Raises:
            ToolError: the node is not in the API; the name has a wrong form; the API refuses the call.
                A failure of ktest-api (the API, the time) also gives a ToolError with its message."""
        ask(self.api.k8s.cordon, node)
        return {"cordoned": node}

    def k8s_uncordon(self, node: str) -> dict[str, str]:
        """Let new pods run on a node again (kubectl uncordon). node is the name of the Node object.

        Returns:
            The node.

        Raises:
            ToolError: the node is not in the API; the name has a wrong form; the API refuses the call.
                A failure of ktest-api (the API, the time) also gives a ToolError with its message."""
        ask(self.api.k8s.uncordon, node)
        return {"uncordoned": node}


def tool_names(cls: type) -> list[str]:
    """Get the names of the tools of a tool class: its public methods.

    Returns:
        The names, in the order of the class.

    Raises:
        Nothing."""
    return [name for name in vars(cls) if not name.startswith("_")]


READ_HINT = ToolAnnotations(read_only_hint=True)
WRITE_HINT = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False)


# The files that can hold a secret: keys, kubeconfigs, password files. Each profile names its
# exclude_files; node_file reads only the exclude_files of its profile.
SECRET_GLOBS = (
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
)


@dataclasses.dataclass(frozen=True)
class Profile:
    """The tools of a server: the tool classes, and the globs of the files that node_file refuses (on
    the normalized path that the agent gives, in lower case)."""

    tools: tuple[type, ...]
    exclude_files: tuple[str, ...]


PROFILES: dict[str, Profile] = {
    "read": Profile(
        tools=(ReadTools,),
        exclude_files=SECRET_GLOBS,
    ),
    "k8s-write": Profile(
        tools=(ReadTools, K8sWriteTools),
        exclude_files=SECRET_GLOBS,
    ),
}

# The hint and the name of each tool class.
HINTS: dict[type, ToolAnnotations] = {ReadTools: READ_HINT, K8sWriteTools: WRITE_HINT}
CATEGORIES: dict[type, str] = {ReadTools: "read", K8sWriteTools: "k8s-write"}

AUDIT_LIMIT = 200  # characters of the arguments in the log line of a call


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


class AuditedServer(MCPServer):
    """An MCPServer that writes one log line for each call of a tool: the tool, the arguments (at most
    200 characters, as JSON), the profile, the outcome and the characters of the answer. With a
    RateLimit, it refuses a call over the limit. A node tool (node_*) runs alone on its node: the calls
    for one node wait for each other, so heavy reads do not pile up."""

    def __init__(self, profile: str, rate_limit: RateLimit | None = None) -> None:
        """Make the server for the profile. It has no tools yet. Raises nothing."""
        super().__init__("ktest-mcp", instructions=INSTRUCTIONS)
        self.profile = profile
        self.rate_limit = rate_limit
        self.node_locks: dict[str, anyio.Lock] = {}

    @override
    async def call_tool(self, name: str, arguments: dict[str, Any], context: Context[Any, Any] | None = None) -> Any:
        """Call the tool, as MCPServer does, and log the call.

        Returns:
            The result of MCPServer.call_tool.

        Raises:
            ToolError: as MCPServer.call_tool, or the call is over the rate limit. The log line tells
                "error" then."""
        outcome, size = "error", 0
        try:
            if self.rate_limit is not None:
                self.rate_limit.count(name, time.monotonic())
            node = arguments.get("node")
            if name.startswith("node_") and isinstance(node, str):
                async with self.node_locks.setdefault(node, anyio.Lock()):
                    result = await super().call_tool(name, arguments, context)
            else:
                result = await super().call_tool(name, arguments, context)
            outcome, size = "ok", answer_size(result)
            return result
        finally:
            args = json.dumps(arguments, default=str)[:AUDIT_LIMIT]
            log.info("call %s %s profile=%s %s size=%d", name, args, self.profile, outcome, size)


def answer_size(result: Any) -> int:
    """Count the characters of the text of a tool result.

    Returns:
        The sum of the text of each content item, 0 if the result has no content.

    Raises:
        Nothing."""
    content = result.content if isinstance(result, CallToolResult) else []
    return sum(len(getattr(c, "text", "") or "") for c in content)


def build(
    profile: str, api: Platform, ci: concourse.Concourse | None = None, rate_limit: int | None = None
) -> MCPServer:
    """Make the server with the tools of the profile. Without a Concourse: no ci_build_log. With
    rate_limit, each tool takes at most that many calls per minute. It logs the count of the tools.

    Returns:
        The MCPServer. It does not run yet.

    Raises:
        KeyError: the profile is not in PROFILES."""
    chosen = PROFILES[profile]
    objects: dict[type, object] = {
        ReadTools: ReadTools(api, ci, chosen.exclude_files),
        K8sWriteTools: K8sWriteTools(api),
    }
    skip = set() if ci is not None else {"ci_build_log"}
    server = AuditedServer(profile, RateLimit(rate_limit) if rate_limit else None)
    counts = []
    for cls in chosen.tools:
        names = [n for n in tool_names(cls) if n not in skip]
        for name in names:
            server.add_tool(getattr(objects[cls], name), annotations=HINTS[cls])
        counts.append(f"{len(names)} {CATEGORIES[cls]}")
    total = sum(int(c.split()[0]) for c in counts)
    log.info("profile %s: %d tools (%s)", profile, total, ", ".join(counts))
    return server


def http_address(value: str) -> tuple[str, int]:
    """Read the value of --http: HOST:PORT, [IPv6]:PORT, or only PORT (the host is then 127.0.0.1).

    Returns:
        The host and the port.

    Raises:
        argparse.ArgumentTypeError: the port is not a number from 1 to 65535."""
    host, _, port = value.rpartition(":")
    if not port.isdigit() or not 1 <= int(port) <= 65535:
        raise argparse.ArgumentTypeError(f"{value!r}: give HOST:PORT, with a port from 1 to 65535")
    return host.removeprefix("[").removesuffix("]") or "127.0.0.1", int(port)


def positive(value: str) -> int:
    """Read a number of 1 or more for an option.

    Returns:
        The number.

    Raises:
        argparse.ArgumentTypeError: the value is not a number of 1 or more."""
    if not value.isdigit() or int(value) < 1:
        raise argparse.ArgumentTypeError(f"{value!r}: give a number of 1 or more")
    return int(value)


def loopback(host: str) -> bool:
    """Tell if a host is a loopback address or localhost.

    Returns:
        True for localhost, 127.0.0.0/8 and ::1.

    Raises:
        Nothing."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def read_token(path: str) -> str:
    """Read the bearer token from a file that only its owner can read.

    Returns:
        The token, without the white space at its ends.

    Raises:
        ValueError: the group or other users can read or write the file, or the file is empty.
        OSError: the file cannot be read."""
    mode = os.stat(path).st_mode
    if mode & 0o077:
        raise ValueError(f"{path}: the group or other users have access (mode {mode & 0o777:o}): chmod 600 the file")
    with open(path, encoding="utf-8") as f:
        token = f.read().strip()
    if not token:
        raise ValueError(f"{path}: the file is empty")
    return token


class BearerToken:
    """An ASGI middleware: each HTTP request must have the header "Authorization: Bearer <token>". Else
    the answer is 401, and no tool runs."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        """Wrap the app. Raises nothing."""
        self.app = app
        self.expected = f"Bearer {token}".encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Check the token of an HTTP request, then call the app. Returns nothing. Raises the exceptions
        of the app."""
        if scope["type"] == "http":
            got = Headers(scope=scope).get("authorization", "").encode()
            if not hmac.compare_digest(got, self.expected):
                refusal = PlainTextResponse("a bearer token is necessary", 401, {"WWW-Authenticate": "Bearer"})
                await refusal(scope, receive, send)
                return
        await self.app(scope, receive, send)


LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


def transport_security(host: str, allowed_hosts: list[str]) -> TransportSecuritySettings:
    """Make the Host and Origin checks of the MCP SDK for the bind host, the localhost forms and
    allowed_hosts (names or addresses, without a port). Each port is allowed.

    Returns:
        The settings: a request with another Host gets 421, a request with another Origin gets 403.
        A request without Origin passes.

    Raises:
        Nothing."""
    names = [f"[{h}]" if ":" in h else h for h in dict.fromkeys([host, *LOCAL_HOSTS, *allowed_hosts])]
    hosts = [form for n in names for form in (n, f"{n}:*")]
    origins = [f"{scheme}://{form}" for scheme in ("http", "https") for form in hosts]
    return TransportSecuritySettings(allowed_hosts=hosts, allowed_origins=origins)


def http_app(
    server: MCPServer, host: str, token: str | None = None, allowed_hosts: list[str] | None = None
) -> Starlette:
    """Make the ASGI app of the streamable HTTP transport, at the path /mcp. It checks the Host and the
    Origin header (transport_security). With a token, each request must send it as a bearer token.

    Returns:
        The Starlette app. It does not run yet.

    Raises:
        Nothing."""
    security = transport_security(host, allowed_hosts or [])
    app = server.streamable_http_app(host=host, transport_security=security)
    if token is not None:
        app.add_middleware(BearerToken, token=token)
    return app


def ssh_options(known_hosts: str | None) -> list[str]:
    """Get the ssh options for --known-hosts: check each host key against the file, and refuse a host
    that is not in it.

    Returns:
        StrictHostKeyChecking=yes and UserKnownHostsFile=<file>, or [] without a file (then ktest-api does
        not check the host keys).

    Raises:
        Nothing."""
    if known_hosts is None:
        return []
    return ["StrictHostKeyChecking=yes", f"UserKnownHostsFile={known_hosts}"]


def open_platform(a: argparse.Namespace) -> Platform:
    """Open the Platform of the site from the options. In the profile read, its Kubernetes client is
    read-only. With --known-hosts, SSH checks the host keys.

    Returns:
        The Platform.

    Raises:
        NotFound: the kubeconfig or the inventory does not exist.
        KubeError: the kubeconfig is not valid.
        AnsibleError: the inventory is not valid.
        Unreachable: the cluster does not answer.
        WaitTimeout: the cluster does not answer in time."""
    return Platform(
        inventory=a.inventory,
        ssh_key=a.ssh_key,
        kubeconfig=a.kubeconfig,
        context=a.context,
        user=a.user,
        ssh_options=ssh_options(a.known_hosts),
        share_connections=True,
        read_only=a.profile == "read",
    )


def main() -> None:
    """Read the command line and run the server on stdio until the agent closes it. A wrong argument
    stops the program with the usage text (exit code 2).

    Raises:
        NotFound: the kubeconfig or the inventory does not exist.
        KubeError: the kubeconfig is not valid.
        AnsibleError: the inventory is not valid.
        Unreachable: the cluster does not answer.
        WaitTimeout: the cluster does not answer in time."""
    parser = argparse.ArgumentParser(prog="ktest-mcp", description=__doc__.split("\n\n", maxsplit=1)[0])
    parser.add_argument("--inventory", required=True, help="the Ansible inventory of the nodes")
    parser.add_argument("--user", help="the SSH user (default: from the inventory)")
    parser.add_argument("--ssh-key", help="the private SSH key of that user")
    parser.add_argument(
        "--known-hosts",
        metavar="FILE",
        help="check the SSH host keys against this known_hosts file, and refuse other hosts "
        "(default: no check of the host keys)",
    )
    parser.add_argument("--kubeconfig", help="default: $KUBECONFIG, then ~/.kube/config")
    parser.add_argument("--context", help="the context of the kubeconfig")
    parser.add_argument("--concourse-url", help="a Concourse for the tool ci_build_log (password: $CONCOURSE_PASSWORD)")
    parser.add_argument("--concourse-user", default="ktest", help="a local Concourse user that can only read")
    parser.add_argument("--concourse-team", default="main")
    parser.add_argument(
        "--profile",
        choices=list(PROFILES),
        default="read",
        help="the tools of the server (default: read). read: only reads, with a read-only Kubernetes client. "
        "k8s-write: also " + ", ".join(tool_names(K8sWriteTools)),
    )
    parser.add_argument(
        "--http",
        type=http_address,
        metavar="HOST:PORT",
        help="serve MCP over HTTP at http://HOST:PORT/mcp, not over stdio (default host: 127.0.0.1)",
    )
    parser.add_argument(
        "--token-file",
        help="with --http: a file with the bearer token that each request must send (mode 600). "
        "It is necessary if the host is not loopback",
    )
    parser.add_argument(
        "--allowed-host",
        action="append",
        default=[],
        metavar="NAME",
        help="with --http: a host name or address (no port) that clients use for the server. "
        "The bind host and localhost are always allowed. Give the option once for each name",
    )
    parser.add_argument(
        "--rate-limit",
        type=positive,
        metavar="N",
        help="at most N calls of each tool in each minute (default: no limit)",
    )
    a = parser.parse_args()
    token = None
    if a.token_file:
        if a.http is None:
            parser.error("--token-file needs --http")
        try:
            token = read_token(a.token_file)
        except (OSError, ValueError) as e:
            parser.error(f"--token-file: {e}")
    if a.http is not None and token is None and not loopback(a.http[0]):
        parser.error(f"--http {a.http[0]}: a host that is not loopback needs --token-file")
    ci = None
    if a.concourse_url:
        password = os.environ.get("CONCOURSE_PASSWORD")
        if password is None:
            parser.error("--concourse-url needs the environment variable CONCOURSE_PASSWORD")
        ci = concourse.Concourse(a.concourse_url, a.concourse_user, password, team=a.concourse_team)
    # stdout carries the MCP messages, so the log goes to stderr.
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    with open_platform(a) as api:
        server = build(a.profile, api, ci, a.rate_limit)
        if a.http is None:
            server.run("stdio")
            return
        host, port = a.http
        log.info("serve MCP at http://%s:%d/mcp", host, port)
        uvicorn.run(http_app(server, host, token, a.allowed_host), host=host, port=port, log_config=None)
