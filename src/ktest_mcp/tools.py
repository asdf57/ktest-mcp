"""The tools: ReadTools (they change nothing). Each public method of a tool class is a tool.

A tool calls only methods of ktest-api that run a fixed command or a fixed API request. No tool calls
node.run() or netns.run(): ktest-api cannot judge an arbitrary command. tests/test_no_run.py fails if one does.

The Limits of the profile (ktest-api) refuse a kind or a path. The Bounds of the profile bound the size:
each call of ktest-api that can return much data gets its size parameter (limit=, tail=, max_bytes=) from
bound(). tests/test_bounds.py fails if a call has no size parameter. A tool has no numeric default of its own."""

import collections
import dataclasses
import datetime
import re
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal, ParamSpec, TypeVar

from ktest_api import (
    Device,
    Error,
    Event,
    Interface,
    Items,
    JSONError,
    K8sNode,
    LogLine,
    NftChain,
    NftRule,
    Node,
    NodeUsage,
    Platform,
    ServiceEndpoints,
    Table,
    Workload,
    concourse,
    deb,
)
from mcp.server.mcpserver.exceptions import ToolError

from .redact import LAST_APPLIED, ReadKind, api_version, redact

if TYPE_CHECKING:
    from .profiles import Bounds, Profile  # profiles.py imports this module for the tool classes

P = ParamSpec("P")
R = TypeVar("R")

# Filesystems that node_filesystems leaves out unless pseudo=true: they use no disk.
PSEUDO_FILESYSTEMS = {"tmpfs", "devtmpfs", "overlay", "squashfs", "nsfs", "efivarfs"}

PRESSURE = ("cpu", "memory", "io")

# The families of nftables: the argument family of node_nftables_chains and node_nftables.
NftFamily = Literal["ip", "ip6", "inet", "arp", "bridge", "netdev"]

# The field of a row of k8s_top_pods that each value of its argument sort sorts by.
TOP_SORT = {"cpu": "cpu_cores", "memory": "memory_bytes"}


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


def bound(arg: int | None, ceiling: int, name: str) -> int:
    """The size for a call of ktest-api: the value of the agent, at most the ceiling (a field of Bounds).
    No value gives the ceiling.

    Returns:
        min(arg or ceiling, ceiling).

    Raises:
        ToolError: arg is less than 1."""
    if arg is not None and arg < 1:
        raise ToolError(f"{name} must be 1 or more")
    return min(arg or ceiling, ceiling)


def literal(text: str | None, chars: int, name: str) -> str | None:
    """Check a free-text argument of the agent: at most `chars` characters.

    Returns:
        The text as it is, or None for None.

    Raises:
        ToolError: the text is longer than chars, or it has a NUL character."""
    if text is not None and len(text) > chars:
        raise ToolError(f"{name} must have at most {chars} characters")
    if text is not None and "\x00" in text:
        raise ToolError(f"{name} must not have a NUL character")
    return text


# The suffixes of a Kubernetes quantity, and their factors.
QUANTITY_SUFFIXES = {
    "Ki": 2**10,
    "Mi": 2**20,
    "Gi": 2**30,
    "Ti": 2**40,
    "Pi": 2**50,
    "Ei": 2**60,
    "n": 1e-9,
    "u": 1e-6,
    "m": 1e-3,
    "": 1,
    "k": 1e3,
    "M": 1e6,
    "G": 1e9,
    "T": 1e12,
    "P": 1e15,
    "E": 1e18,
}
QUANTITY = re.compile(r"([0-9.]+(?:[eE][+-]?[0-9]+)?)(Ki|Mi|Gi|Ti|Pi|Ei|n|u|m|k|M|G|T|P|E|)")


def quantity(text: str | None) -> float | None:
    """Read a Kubernetes quantity, for example "4", "3800m", "16318472Ki" or "2Gi".

    Returns:
        The value as a number (cores or bytes), or None if the text is None or not a quantity.

    Raises:
        Nothing."""
    match = QUANTITY.fullmatch(text or "")
    if match is None:
        return None
    try:
        return float(match.group(1)) * QUANTITY_SUFFIXES[match.group(2)]
    except ValueError:
        return None


def percent(used: float | None, total: float | None) -> int | None:
    """The part of total that used is, in percent.

    Returns:
        The rounded percent, or None if a value is None or total is 0.

    Raises:
        Nothing."""
    if used is None or not total:
        return None
    return round(100 * used / total)


def file_text(node: Node, path: str, max_bytes: int) -> str | None:
    """Read a file for a tool with node.file(), at most max_bytes bytes. The read ends after the max_seconds
    of the profile.

    Returns:
        The text of the file, or None if the file does not exist.

    Raises:
        ToolError: node.file() raises a ktest_api.Error (for example Refused)."""
    found = ask(node.file, path, max_bytes=max_bytes)
    return found.text if found is not None else None


# The value of plain() for a value that is not plain data: the caller leaves it out.
SKIP = object()


def plain(value: Any) -> Any:
    """Convert a value to plain data for a tool result. The only serializer of the tools.

    - str, int, float, bool and None stay as they are.
    - A list or a tuple becomes a list. A dict keeps its str keys.
    - A dataclass becomes a dict of its fields. The field raw is always left out: a Kubernetes tool adds
      raw itself, with the values removed (api_row).
    - Each other value (a back-reference such as Interface.netns, a node or a client) is left out.

    Returns:
        The plain data, or SKIP if the value is not plain data.

    Raises:
        Nothing."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (list, tuple)):
        return [v for v in (plain(i) for i in value) if v is not SKIP]
    if isinstance(value, dict):
        pairs = ((k, plain(v)) for k, v in value.items() if isinstance(k, str))
        return {k: v for k, v in pairs if v is not SKIP}
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        fields = (f.name for f in dataclasses.fields(value) if f.name != "raw")
        pairs = ((name, plain(getattr(value, name))) for name in fields)
        return {k: v for k, v in pairs if v is not SKIP}
    return SKIP


def as_dicts(items: list[Any]) -> list[dict[str, Any]]:
    """Convert dataclass objects to plain dicts with plain().

    Returns:
        One dict for each item, in the same order.

    Raises:
        Nothing."""
    return [plain(i) for i in items]


class ReadTools:
    """The tools that only read. Each public method is a tool, and the server always offers it."""

    def __init__(self, api: Platform, profile: "Profile", ci: concourse.Concourse | None = None) -> None:
        """Keep the Platform, the profile and the Concourse for ci_build_log (None: the server has no CI
        tool). Raises nothing."""
        self.api = api
        self.profile = profile
        self.ci = ci  # None: the server has no CI tool

    def _node(self, name: str) -> Node:
        """Returns the node with this name or address. Raises ToolError if the site has no such node."""
        node = ask(self.api.node, name)
        if node is None:
            raise ToolError(f"no node {name!r}; nodes: {[n.name for n in self.api.nodes]}")
        return node

    def nodes(self) -> dict[str, Any]:
        """The nodes of the site: the name to give the other tools, the address, the inventory groups,
        and if the node is in the cluster.

        Returns:
            items: one row for each node of the inventory.

        Raises:
            Nothing."""
        return {
            "items": [
                {"name": n.name, "address": n.address, "groups": n.inventory.groups, "in_cluster": n.in_cluster}
                for n in self.api.nodes
            ]
        }

    def node_journal(
        self,
        node: str,
        units: list[str] | None = None,
        match: str | None = None,
        boot: int | None = 0,
        since: str | None = None,
        until: str | None = None,
        priority: str | None = None,
        kernel: bool = False,
        tail: int | None = None,
    ) -> dict[str, Any]:
        """The journal entries of a node. units: exact unit names, no globs. boot: 0 is the current boot,
        -1 the previous, null all boots. since/until: a journalctl time ("-10m", "2026-12-15 10:00:00").
        match: only the entries whose message contains this text (plain text, case-sensitive, at most the
        text_arg_chars of the profile). priority: for example "err" or "0..3". kernel=true gives the kernel
        messages (as dmesg). t is the seconds since the boot. tail: the node sends only the newest `tail`
        entries that match. Bound: the journal_entries of the profile; a larger value or no value gives it.
        Older entries are expected: use since/until for an earlier time.
        Filters: units, match, boot, since, until, priority, kernel, tail.

        Returns:
            tail: the tail that the tool applied. items: the entries that the node sent, oldest first. They
            are empty if nothing matches or the boot is not in the journal.

        Raises:
            ToolError: the node is not in the site; match has a wrong length; tail is less than 1; a unit
                is a glob (it has *, ? or [); a unit, a priority or a time has a wrong form. A failure of
                ktest-api (SSH, a command, the API, the time) also gives a ToolError with its message."""
        check_match(match, self.profile.bounds.text_arg_chars)
        exact_units(units or [])
        size = bound(tail, self.profile.bounds.journal_entries, "tail")
        j = ask(
            self._node(node).journal.entries,
            units=units,
            match=re.escape(match) if match else None,
            boot=boot,
            since=since,
            until=until,
            priority=priority,
            kernel=kernel,
            tail=size,
        )
        return {"tail": size, "items": as_dicts(j.entries)}

    def node_file(self, node: str, path: str) -> dict[str, Any] | None:
        """The content of a file on a node. A sysctl is also a file.
        - The path must be absolute and match an allowed path of the profile (for example /etc/hosts,
          /var/log/*, /proc/sys/net/ipv4/ip_forward, /sys/class/net/*). The real path of a symlink must also match.
        - The tool reads as the SSH user, without sudo.
        - The answer has at most the file_bytes of the profile (Bounds). truncated tells if the file is longer.
        - A read that does not end in the max_seconds of the profile (a FIFO) fails.

        Returns:
            null if the file does not exist. Else truncated and text: the content.

        Raises:
            ToolError: the node is not in the site; the profile refuses the path or its real path; the node
                refuses the read (permission denied); the path is not a file that head can read. A failure
                of ktest-api (SSH, the time) also gives a ToolError with its message."""
        found = ask(self._node(node).file, path, max_bytes=self.profile.bounds.file_bytes)
        if found is None:
            return None
        return {"truncated": found.truncated, "text": found.text}

    def node_processes(self, node: str, name: str = "") -> dict[str, Any]:
        """The processes on a node whose command name contains name (literal; empty: all). Each has
        its state as the STAT column of ps (R, S, D, Z, ...), its age in seconds and its command line. The
        command line is not redacted: it can hold a secret that a program got as an argument.
        Filters: name.

        Returns:
            items: the processes. They are empty if no process matches.

        Raises:
            ToolError: the node is not in the site; name is longer than the text_arg_chars of the profile. A
                failure of ktest-api (SSH, a command, the API, the time) also gives a ToolError with its message."""
        chars = self.profile.bounds.text_arg_chars
        if len(name) > chars:
            raise ToolError(f"name must have at most {chars} characters")
        return {"items": as_dicts(ask(self._node(node).processes, re.escape(name)))}

    def node_packages(self, node: str, pattern: str = "*") -> dict[str, Any]:
        """The dpkg packages on a node whose names match pattern: a package name with the glob
        characters *, ? and [...], for example "kube*".
        Filters: pattern.

        Returns:
            items: the packages. They are empty if none matches.

        Raises:
            ToolError: the node is not in the site; the pattern has a wrong form. A failure of ktest-api (SSH,
                a command, the API, the time) also gives a ToolError with its message."""
        return {"items": as_dicts(ask(self._node(node).dpkg.packages, pattern))}

    def node_apt_history(self, node: str, package: str | None = None, since: str | None = None) -> dict[str, Any]:
        """The apt runs of a node from /var/log/apt/history.log and its rotated files, newest first: the start
        and the end, the command line, the user, the error, and the changes (install, upgrade, downgrade,
        reinstall, remove, purge) with the package, the architecture, the old and new versions, and
        automatic (a dependency). The times are the local time of the node, as apt writes them. package:
        only the events that change this package (a name, or name:arch). since: only the events that start
        at this local time of the node or later, for example "2026-12-01 10:00:00". The items are newest
        first, so the first page has the newest events.
        Filters: package, since.

        Returns:
            items: the events. They are empty if the node has no apt history, or if none matches.

        Raises:
            ToolError: the node is not in the site; package or since has a wrong form. A failure of
                ktest-api (SSH, a command, the time) also gives a ToolError with its message."""
        start = local_time(since) if since is not None else None
        events = ask(self._node(node).dpkg.history, since=start, package=package)
        return {"items": [apt_row(e) for e in events]}

    def node_kernel_problems(self, node: str, boot: int | None = 0, tail: int | None = None) -> dict[str, Any]:
        """A short form for common kernel problems: hung tasks, OOM kills, Oops and BUG, lockups,
        segfaults, disk I/O errors, a full conntrack table. boot: 0 is the current boot, -1 the previous,
        null all boots. For other messages, or the messages around one, use node_journal with kernel=true
        and since/until. tail: the node sends only the newest `tail` entries that match. Bound: the
        journal_entries of the profile; a larger value or no value gives it.
        Filters: boot, tail.

        Returns:
            tail: the tail that the tool applied. items: the entries that the node sent, oldest first. They are
            empty if there is no problem.

        Raises:
            ToolError: the node is not in the site; tail is less than 1. A failure of ktest-api (SSH, a
                command, the API, the time) also gives a ToolError with its message."""
        size = bound(tail, self.profile.bounds.journal_entries, "tail")
        j = ask(self._node(node).journal.kernel_problems, boot=boot, tail=size)
        return {"tail": size, "items": as_dicts(j.entries)}

    def node_journal_boots(self, node: str) -> dict[str, Any]:
        """The boots in the journal of a node, oldest first. index is the boot for node_journal. The
        times of the first and last entry are Unix seconds; the last entry before a crash is the last
        sign of life.

        Returns:
            items: the boots.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        return {"items": as_dicts(ask(self._node(node).journal.boots))}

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
        size = self.profile.bounds.file_bytes
        mem = ask(parse_meminfo, n.name, file_text(n, "/proc/meminfo", size) or "")
        load = ask(parse_loadavg, n.name, file_text(n, "/proc/loadavg", size) or "")
        keys = ("MemTotal", "MemAvailable", "Cached", "SwapTotal", "SwapFree")
        return {
            "memory_mib": {k: mem.get(k) for k in keys},
            "load": load,
            "cpus_online": (file_text(n, "/sys/devices/system/cpu/online", size) or "").strip(),
            "pressure": {x: file_text(n, f"/proc/pressure/{x}", size) for x in PRESSURE},
        }

    def node_filesystems(self, node: str, pseudo: bool = False) -> dict[str, Any]:
        """The mounted filesystems of a node with their size, use and inodes, in bytes. By default it leaves
        out tmpfs, overlay and the other filesystems that use no disk. pseudo=true keeps them.

        Returns:
            items: one row for each mount, with used_percent (0 if the size is 0).

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        found = ask(self._node(node).filesystems)
        return {
            "items": [
                dict(plain(f), used_percent=round(100 * f.used / f.size) if f.size else 0)
                for f in found
                if pseudo or f.kind not in PSEUDO_FILESYSTEMS
            ]
        }

    def node_certificates(self, node: str) -> dict[str, Any]:
        """The Kubernetes certificates of a node (the exact paths of allowed_certificate_paths in the profile) with
        their end date and the days that are left. A path that does not exist on the node is not in the list. A
        pattern (with "*", "?" or "[") is not read: it only allows a real path.

        Returns:
            items: the certificates. They are empty if the node has none of the paths.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        n = self._node(node)
        now = time.time()
        found = []
        for path in self.profile.limits.allowed_certificate_paths or ():
            if any(c in path for c in "*?["):
                continue  # a pattern: it allows the real path of a symlink
            cert = ask(n.certificate, path)
            if cert is not None:
                found.append(dict(plain(cert), days_left=int((cert.not_after - now) / 86400)))
        return {"items": found}

    def node_iptables_chains(self, node: str, table: Table = "filter") -> dict[str, Any]:
        """The IPv4 iptables chains of a table of a node, and the number of rules of each chain. table: filter,
        nat, mangle, raw or security. node_iptables gives the rules of one chain.

        Returns:
            table, and items: the chain and its rule_count, in the order of iptables-save.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        chains = ask(self._node(node).netns.iptables, table)
        return {"table": table, "items": [{"chain": c, "rule_count": len(r)} for c, r in chains.items()]}

    def node_iptables(self, node: str, chain: str, table: Table = "filter") -> dict[str, Any] | None:
        """The IPv4 iptables rules of one chain of a table of a node, in the form of iptables-save. table:
        filter, nat, mangle, raw or security. node_iptables_chains gives the chains.

        Returns:
            table, chain, and items: the rules. null if the table has no such chain.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        chains = ask(self._node(node).netns.iptables, table)
        if chain not in chains:
            return None
        return {"table": table, "chain": chain, "items": chains[chain]}

    def node_nftables_chains(self, node: str, family: NftFamily | None = None) -> dict[str, Any]:
        """The nftables chains of a node, and the number of rules of each chain, in the order of nft. A base
        chain has a type, a hook, a priority and a policy; a regular chain has "" and null. family: only the
        chains of this family (ip, ip6, inet, arp, bridge or netdev). node_nftables gives the rules of one
        chain. nft runs under sudo: it needs root to read the ruleset.
        Filters: family.

        Returns:
            items: the chains. They are empty if the node has no nftables rules.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        found = ask(self._node(node).netns.nftables)
        return {"items": [nft_chain_row(c) for c in found.chains if family in (None, c.family)]}

    def node_nftables(self, node: str, family: NftFamily, table: str, chain: str) -> dict[str, Any] | None:
        """The nftables rules of one chain of a node, in the order of nft: the handle, a short text of the
        expressions (not the exact syntax of nft; a rule of iptables-nft shows "xt match <name>"), the packets
        and the bytes of its counter (null without a counter), and the comment. node_nftables_chains gives
        the chains. nft runs under sudo: it needs root to read the ruleset.

        Returns:
            family, table, chain, and items: the rules. null if the node has no such chain.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        found = ask(self._node(node).netns.nftables)
        if not any((c.family, c.table, c.name) == (family, table, chain) for c in found.chains):
            return None
        rules = [r for r in found.rules if (r.family, r.table, r.chain) == (family, table, chain)]
        return {"family": family, "table": table, "chain": chain, "items": [nft_rule_row(r) for r in rules]}

    def node_containers(
        self, node: str, state: str | None = None, pod: str | None = None, name: str | None = None
    ) -> dict[str, Any]:
        """The containers of the container runtime on a node, also the exited ones, oldest first. The filters:
        state (created, running, exited or unknown), pod (the exact name of the pod) and name (the exact name
        of the container in its pod). It works also when the API server is down.
        Filters: state, pod, name.

        Returns:
            items: the containers. They are empty if none matches.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        found = ask(self._node(node).cri.containers, state=state)
        return {"items": as_dicts([c for c in found if pod in (None, c.pod_name) and name in (None, c.name)])}

    def node_images(self, node: str, name: str | None = None) -> dict[str, Any]:
        """The container images of the container runtime on a node (crictl images): the ID, the tags, the
        digests, the size in bytes and pinned (null if crictl does not show it). name: only the images with a
        tag or a digest that contains this text (literal, at most the text_arg_chars of the profile).
        Filters: name.

        Returns:
            items: the images. They are empty if none matches.

        Raises:
            ToolError: the node is not in the site; name is too long. A failure of ktest-api (SSH, a command,
                the time) also gives a ToolError with its message."""
        literal(name, self.profile.bounds.text_arg_chars, "name")
        found = ask(self._node(node).cri.images)
        return {"items": as_dicts([i for i in found if name is None or any(name in t for t in i.tags + i.digests)])}

    def node_sandboxes(self, node: str, namespace: str | None = None, state: str | None = None) -> dict[str, Any]:
        """The pod sandboxes of the container runtime on a node (crictl pods), oldest first: the ID, the pod, the
        namespace, the state (ready or notready), the attempt, the labels and the annotations. created is seconds
        since the boot. It works also when the API server is down. The tool removes the annotation
        kubectl.kubernetes.io/last-applied-configuration: it can hold a secret.
        Filters: namespace, state.

        Returns:
            items: the sandboxes. They are empty if none matches.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the time) also
                gives a ToolError with its message."""
        found = ask(self._node(node).cri.sandboxes, namespace=namespace, state=state)
        return {"items": [sandbox_row(plain(s)) for s in found]}

    def node_unit(self, node: str, name: str) -> dict[str, Any] | None:
        """The state of one systemd unit of a node now: the load state, the active state and the sub state, the
        result, the restarts, the main pid, the exit of the last main process (exec_main_code: 1 exited, 2
        killed, 3 dumped; exec_main_status: the exit code or the signal) and the unit file. The times are
        seconds since the boot. "kubelet" is the unit kubelet.service. systemctl runs as the SSH user and
        sends a fixed list of properties: never the Environment.

        Returns:
            The unit, or null if systemd has no such unit.

        Raises:
            ToolError: the node is not in the site; the name is not one unit name (a glob is refused). A
                failure of ktest-api (SSH, a command, the time) also gives a ToolError with its message."""
        found = ask(self._node(node).systemd.unit, name)
        return plain(found) if found is not None else None

    def node_conntrack(self, node: str) -> dict[str, Any] | None:
        """The connection tracking table of a node (the host network namespace): count and max (the entries
        now and the most entries), and the counters of the kernel since the boot, summed over the CPUs: found,
        invalid, insert_failed, drop (a full table), early_drop, search_restart. A counter is null if the
        kernel does not count it. used_percent is count of max.

        Returns:
            The table, or null if the module nf_conntrack is not loaded.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the time) also
                gives a ToolError with its message."""
        found = ask(self._node(node).conntrack)
        if found is None:
            return None
        return dict(plain(found), used_percent=percent(found.count, found.max))

    def node_modules(self, node: str, name: str | None = None) -> dict[str, Any]:
        """The loaded kernel modules of a node: the name, the size in bytes, the modules that use it (used_by)
        and the state. name: only the modules whose name contains this text (literal, at most the
        text_arg_chars of the profile).
        Filters: name.

        Returns:
            items: the modules. They are empty if none matches.

        Raises:
            ToolError: the node is not in the site; name is too long. A failure of ktest-api (SSH, a command,
                the time) also gives a ToolError with its message."""
        literal(name, self.profile.bounds.text_arg_chars, "name")
        found = ask(self._node(node).kernel_modules)
        return {"items": as_dicts([m for m in found if name is None or name in m.name])}

    def node_sysctls(self, node: str, names: list[str]) -> dict[str, Any]:
        """The values of sysctls of a node (the host network namespace), as `sysctl -n` shows them. A name is
        "net.ipv4.ip_forward", or "net/ipv4/conf/eth0.100/rp_filter" for an interface name with a dot. At most
        the sysctl_names of the profile. The tool reads as the SSH user: a sysctl that only root can read is
        an error. The file of each name under /proc/sys must match an allowed path of the profile (net, kernel,
        vm, and fs without fs.binfmt_misc).

        Returns:
            items: the name and the value of each name, in the order of names. value is null if the kernel has
            no such sysctl.

        Raises:
            ToolError: the node is not in the site; there are no names or too many; a name has a wrong form;
                the profile refuses the file of a name; the node refuses a read (a sysctl that only root can
                read), or a name is a group of sysctls.
                A failure of ktest-api (SSH, a command, the time) also gives a ToolError with its message."""
        most = self.profile.bounds.sysctl_names
        if not 1 <= len(names) <= most:
            raise ToolError(f"names must have 1 to {most} names")
        found = ask(self._node(node).sysctl, names)
        return {"items": [{"name": n, "value": found.get(n)} for n in names]}

    def node_interfaces(self, node: str) -> dict[str, Any]:
        """The network interfaces of a node: the name, the kind, the MTU, up or down, the addresses.

        Returns:
            items: the interfaces.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        return {"items": as_dicts(ask(self._node(node).netns.interfaces))}

    def node_link(self, node: str, interface: str) -> dict[str, Any] | None:
        """One network interface of a node: the kind, the MTU, up or down, the addresses and the MAC. A vxlan
        interface also has vxlan: the VNI (id), the UDP port, the local address, the remote address, the
        underlay device, learning and udp_csum.

        Returns:
            The interface, or null if the node has no interface with this name.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        found = ask(self._node(node).netns.interface, interface)
        return plain(found) if found is not None else None

    def node_link_stats(self, node: str, interface: str, match: str | None = None) -> dict[str, Any] | None:
        """The counters of one network interface of a node: the counters of the kernel (source "kernel", from
        ip -s -s link: rx_bytes, rx_dropped, rx_missed_errors, tx_errors, ...) and of the driver (source
        "driver", from ethtool -S: for example the drops of the hardware and of each queue). match: only the
        counters whose name contains this text (plain text, case-sensitive, at most the text_arg_chars of the
        profile), for example "drop". The commands run as the SSH user.
        Filters: match.

        Returns:
            interface, driver_counters (false if the driver has no counters, for example a vxlan interface),
            and items: the counters. null if the node has no interface with this name.

        Raises:
            ToolError: the node is not in the site; match has a wrong length. A failure of ktest-api (SSH, a
                command, the time) also gives a ToolError with its message."""
        check_match(match, self.profile.bounds.text_arg_chars)
        found = ask(self._node(node).netns.interface, interface)
        if found is None:
            return None
        stats = ask(found.stats)
        counters = [("kernel", stats.kernel), ("driver", stats.driver or {})]
        return {
            "interface": stats.name,
            "driver_counters": stats.driver is not None,
            "items": [
                {"source": source, "name": name, "value": value}
                for source, values in counters
                for name, value in values.items()
                if match is None or match in name
            ],
        }

    def node_fdb(self, node: str, interface: str) -> dict[str, Any] | None:
        """The forwarding database (FDB) of a bridge or a vxlan interface of a node: the MAC, the remote
        tunnel address (destination) of a vxlan entry, the VLAN, the bridge (master), the state and the
        flags. For Flannel, flannel.1 has one entry for each remote node. bridge runs as the SSH user.

        Returns:
            items: the entries. null if the node has no interface with this name.

        Raises:
            ToolError: the node is not in the site; the interface name has a wrong form. A failure of
                ktest-api (SSH, a command, the API, the time) also gives a ToolError with its message."""
        found = ask(self._node(node).netns.fdb, interface)
        return {"items": as_dicts(found)} if found is not None else None

    def node_neighbors(self, node: str, interface: str | None = None) -> dict[str, Any]:
        """The neighbor table of a node (ARP and NDP): the IP address, the interface, the MAC, the states
        and if the neighbor is a router. interface: only the entries of that interface.
        Filters: interface.

        Returns:
            items: the entries. They are empty if none matches.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        found = ask(self._node(node).netns.neighbors)
        return {"items": as_dicts([n for n in found if interface in (None, n.device)])}

    def node_sockets(self, node: str) -> dict[str, Any]:
        """The listening TCP and UDP sockets of a node, with the processes that have them: the protocol,
        the state, the local address, the interface after "%", the port, and the name and the pid of each
        process. A socket of the kernel (for example the UDP port of vxlan) has no process. ss runs under
        sudo.

        Returns:
            items: the sockets. They are empty if no socket listens.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        return {"items": as_dicts(ask(self._node(node).netns.sockets))}

    def node_routes(self, node: str) -> dict[str, Any]:
        """The IPv4 routes of the main table of a node. A route has the destination, the gateway, the device,
        the protocol, the scope, the source address, the metric, the type and the flags. node_route_rules
        gives the routing policy rules.

        Returns:
            items: the routes.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        return {"items": as_dicts(ask(self._node(node).netns.routes))}

    def node_route_rules(self, node: str) -> dict[str, Any]:
        """The routing policy rules of a node (ip rule). A rule has the priority, the selectors, the table and
        the action.

        Returns:
            items: the rules.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        return {"items": as_dicts(ask(self._node(node).netns.route_rules))}

    def node_facts(self, node: str) -> dict[str, Any]:
        """The basic facts of a node: the hostname, the OS name and version, the kernel, the architecture,
        the count and the model of the CPUs, the memory in bytes, the uptime in seconds, the boot time (Unix
        seconds), if the clock is in sync (NTP), and the clock offset in seconds (null if
        systemd-timesyncd does not run).

        Returns:
            The facts.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        return plain(ask(self._node(node).facts))

    def node_kernel_cmdline(self, node: str) -> dict[str, Any]:
        """The parameters of the kernel command line of the running kernel (/proc/cmdline), as the kernel
        reads them. A flag (a parameter with no "=") has the value null.

        Returns:
            params: the last value of each parameter; params_all: each value of each parameter, in the order
            of the line (a parameter can be on the line more than once, for example console).

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the time) also
                gives a ToolError with its message."""
        return plain(ask(self._node(node).kernel_cmdline))

    def node_devices(self, node: str) -> dict[str, Any]:
        """The NICs of a node: each device behind an interface (the address, the bus, the driver, the role pf,
        vf or device, and the NUMA node), with its interfaces. Each interface has the driver, the driver
        version, the firmware and the bus of ethtool -i. An interface that is not in the host network
        namespace (for example a VF in a pod) has driver null.

        Returns:
            items: the devices. They are empty if no interface has a device (a VM with virtio has one).

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        n = self._node(node)
        interfaces = {i.name: i for i in ask(n.netns.interfaces)}
        return {"items": [device_row(d, interfaces) for d in ask(n.devices)]}

    def node_container_logs(
        self,
        node: str,
        container: str,
        tail: int | None = None,
        since: str | None = None,
        until: str | None = None,
        match: str | None = None,
        context: int | None = None,
    ) -> dict[str, Any] | None:
        """The log of a container from the container runtime of a node (crictl logs): also for an exited
        container, and when the API server is down. container: the ID of node_containers, or a prefix of it.
        The stdout and the stderr are in the order of the times. Each line starts with its time (RFC 3339, UTC).
        tail: the last `tail` lines (with match: the last `tail` matches). Bound: the log_lines of the profile;
        a larger value or no value gives it. since/until: RFC 3339 times with a zone, for example
        "2026-12-20T10:00:00Z": only the lines from since to until (both included). match: only the lines that contain
        this text (plain text, case-sensitive, at most the text_arg_chars of the profile). context: with match, also
        this many lines before and after each match (0 to the log_context of the profile); a line "--" separates
        the groups. Without until and match, the source sends at most the log_bytes of the profile. With until or
        match, the tool reads at most the log_scan_bytes of the profile from since on, and filters the lines; until
        does not stop the read. The answer has at most the log_bytes of the profile, from the start of the lines.
        Filters: tail, since, until, match, context.

        Returns:
            tail: the tail that the tool applied; truncated: true if a bound cut the log (the newest lines
            are missing); text: the lines. null if the runtime has no container with that ID.

        Raises:
            ToolError: the node is not in the site; tail is less than 1; the ID has a wrong form; since or
                until is not a RFC 3339 time with a zone; match has a wrong length; context is out of range or
                has no match. A failure of ktest-api (SSH, a command, the time) also gives a ToolError with its
                message."""
        q = log_query(self.profile.bounds, tail, since, until, match, context)
        found = ask(self._node(node).cri.log_lines, container, since=q.since, tail=q.source_tail, max_bytes=q.max_bytes)
        return log_answer(found, q, self.profile.bounds.log_bytes)

    def node_units(self, node: str) -> dict[str, Any]:
        """The systemd units that started in the current boot of a node, in the order of their start,
        with their state, result and restarts. The times are seconds since the boot.

        Returns:
            items: the units.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        return {"items": as_dicts(ask(self._node(node).systemd.unit_timeline))}

    def k8s_get(self, kind: ReadKind, name: str, namespace: str | None = None) -> dict[str, Any] | None:
        """One Kubernetes object of a kind in the list (no Secret). The tool removes the values that can hold
        a secret: env values, probe httpHeaders values, the data of a ConfigMap and the parameters of a
        StorageClass (the keys stay), and the last-applied annotation. It also removes metadata.managedFields.

        Returns:
            The object, or null if it does not exist.

        Raises:
            ToolError: the profile does not read the kind; a name has a wrong form; the API does not know the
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
        limit: int | None = None,
    ) -> dict[str, Any]:
        """The Kubernetes objects of a kind in the list (no Secret), in one namespace or in all namespaces:
        the first `limit` (the API sends only these). The values are removed as in k8s_get. Bound: the
        list_items of the profile; a larger value or no value gives it.
        Filters: namespace, label_selector, field_selector, limit.

        Returns:
            truncated (true if the limit cut the list: the API has more) and the items.
            The items are empty if none matches.

        Raises:
            ToolError: the profile does not read the kind; limit is less than 1; the API does not know the
                kind or refuses the call. A failure of ktest-api (the API, the time) also gives a ToolError
                with its message."""
        found = ask(
            self.api.k8s.list,
            api_version(kind),
            kind,
            namespace=namespace,
            all_namespaces=all_namespaces,
            label_selector=label_selector,
            field_selector=field_selector,
            limit=bound(limit, self.profile.bounds.list_items, "limit"),
        )
        return {"truncated": found.truncated, "items": [redact(i) for i in found]}

    def k8s_logs(
        self,
        namespace: str,
        pod: str,
        container: str | None = None,
        tail: int | None = None,
        previous: bool = False,
        since: str | None = None,
        until: str | None = None,
        match: str | None = None,
        context: int | None = None,
    ) -> dict[str, Any] | None:
        """The log of a container of a pod. previous=true gives the log of the container before its last
        restart. Each line starts with its time (RFC 3339, UTC).
        tail: the last `tail` lines (with match: the last `tail` matches). Bound: the log_lines of the profile;
        a larger value or no value gives it. since/until: RFC 3339 times with a zone, for example
        "2026-12-20T10:00:00Z": only the lines from since to until (both included). match: only the lines that contain
        this text (plain text, case-sensitive, at most the text_arg_chars of the profile). context: with match, also
        this many lines before and after each match (0 to the log_context of the profile); a line "--" separates
        the groups. Without until and match, the source sends at most the log_bytes of the profile. With until or
        match, the tool reads at most the log_scan_bytes of the profile from since on, and filters the lines; until
        does not stop the read. The answer has at most the log_bytes of the profile, from the start of the lines.
        Filters: tail, since, until, match, context.

        Returns:
            tail: the tail that the tool applied; truncated: true if a bound cut the log (the newest lines
            are missing); text: the lines. null if the pod or the container does not exist, or (previous=true)
            if the container has no earlier run.

        Raises:
            ToolError: tail is less than 1; a name has a wrong form; since or until is not a RFC 3339 time with
                a zone; match has a wrong length; context is out of range or has no match; the API refuses the
                call. A failure of ktest-api (the API, the time) also gives a ToolError with its message."""
        q = log_query(self.profile.bounds, tail, since, until, match, context)
        found = ask(
            self.api.k8s.log_lines,
            namespace,
            pod,
            container=container,
            previous=previous,
            since=q.since,
            tail=q.source_tail,
            max_bytes=q.max_bytes,
        )
        return log_answer(found, q, self.profile.bounds.log_bytes)

    def k8s_events(
        self,
        namespace: str | None = None,
        object_name: str | None = None,
        warnings_only: bool = False,
        limit: int | None = None,
        include_raw: bool = False,
    ) -> dict[str, Any]:
        """The Kubernetes events: the reason why a pod does not start, is killed or restarts. namespace:
        null for all namespaces. object_name: only the events of that object. The API sends only the
        first `limit` events, in its own order, not the oldest. The tool sorts them, oldest first. Bound: the
        list_items of the profile; a larger value or no value gives it. include_raw=true adds raw to each
        item: the API object, with the values removed as in k8s_get.
        Filters: namespace, object_name, warnings_only, limit.

        Returns:
            truncated (true if the limit cut the list: the API has more) and the items.
            The items are empty if none matches.

        Raises:
            ToolError: limit is less than 1; a name has a wrong form; the API refuses the call. A failure
                of ktest-api (the API, the time) also gives a ToolError with its message."""
        events = ask(
            self.api.k8s.events,
            namespace=namespace,
            object_name=object_name,
            warnings_only=warnings_only,
            limit=bound(limit, self.profile.bounds.list_items, "limit"),
            raw=include_raw,
        )
        return {"truncated": events.truncated, "items": [event_row(e) for e in events]}

    def k8s_nodes(self, limit: int | None = None, include_raw: bool = False) -> dict[str, Any]:
        """The nodes as the API sees them: the conditions (Ready, MemoryPressure, DiskPressure, ...),
        the taints, if they are cordoned, the allocatable resources and the versions. The API sends only
        the first `limit` nodes. Bound: the list_items of the profile; a larger value or no value gives it.
        include_raw=true adds raw to each item: the API object, with the values removed as in k8s_get.
        Filters: limit.

        Returns:
            truncated (true if the limit cut the list: the API has more) and one item for
            each node.

        Raises:
            ToolError: limit is less than 1; the API refuses the call. A failure of ktest-api (the
                API, the time) also gives a ToolError with its message."""
        size = bound(limit, self.profile.bounds.list_items, "limit")
        nodes = ask(self.api.k8s.nodes, limit=size, raw=include_raw)
        return {"truncated": nodes.truncated, "items": [node_row(n) for n in nodes]}

    def k8s_pods(
        self,
        namespace: str | None = None,
        label_selector: str | None = None,
        node: str | None = None,
        limit: int | None = None,
        include_raw: bool = False,
    ) -> dict[str, Any]:
        """The pods, with the state as the STATUS column of kubectl, ready, restarts and the node. Each pod
        also has its owner ("Kind/name"), its node_selector and tolerations (where it can run), unschedulable
        (the message of the scheduler, or null), start_time, qos_class, priority_class, and its containers:
        the state and its reason (for example CrashLoopBackOff), the exit code, the last terminated state (for
        example OOMKilled), the restarts, the requests and the limits. The API sends only the first `limit`
        pods. Bound: the list_items of the profile; a larger value or no value gives it. include_raw=true adds
        raw to each item: the API object, with the values removed as in k8s_get.
        Filters: namespace, label_selector, node, limit.

        Returns:
            truncated (true if the limit cut the list: the API has more) and the items.
            The items are empty if none matches.

        Raises:
            ToolError: limit is less than 1; a namespace, a label_selector or a node name has a wrong form; the
                API refuses the call. A failure of ktest-api (the API, the time) also gives a
                ToolError with its message."""
        size = bound(limit, self.profile.bounds.list_items, "limit")
        pods = ask(
            self.api.k8s.pods,
            namespace=namespace,
            label_selector=label_selector,
            node=node,
            limit=size,
            raw=include_raw,
        )
        return {"truncated": pods.truncated, "items": [api_row(plain(p), p.raw) for p in pods]}

    def k8s_workloads(
        self,
        kind: Literal["Deployment", "StatefulSet", "DaemonSet"],
        namespace: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """The Deployments, StatefulSets or DaemonSets and their rollout: the pods that they want (desired),
        and the pods that are ready, updated (the newest template) and available; rolled_out (the controller
        has seen the newest spec and each desired pod is updated, ready and available); and the node_selector
        of the pod template (where the pods can run). namespace: only that namespace; null: all namespaces.
        The API sends only the first `limit` workloads. Bound: the list_items of the profile; a larger value
        or no value gives it.
        Filters: kind, namespace, limit.

        Returns:
            truncated (true if the limit cut the list: the API has more) and the items. The items are empty
            if none matches.

        Raises:
            ToolError: limit is less than 1; kind is not Deployment, StatefulSet or DaemonSet; a namespace has
                a wrong form; the API refuses the call. A failure of ktest-api (the API, the time) also gives a
                ToolError with its message."""
        size = bound(limit, self.profile.bounds.list_items, "limit")
        found = ask(self.api.k8s.workloads, kind, namespace=namespace, limit=size)
        return {"truncated": found.truncated, "items": [workload_row(w) for w in found]}

    def k8s_service_endpoints(self, namespace: str, name: str) -> dict[str, Any] | None:
        """A Service and its endpoints, from its EndpointSlices: the type, the cluster IP, the ports (name
        port/protocol->target port, and :node port), the selector, and one item for each address with its
        conditions (ready, serving, terminating), its node, its pod and its ports. A Service with no ready
        endpoint does not answer.

        Returns:
            namespace, name, type, cluster_ip, ports, selector, and items: the endpoints. null if the Service
            does not exist. The items are empty if the Service has no endpoints.

        Raises:
            ToolError: a name has a wrong form; the API refuses the call. A failure of ktest-api (the API, the
                time) also gives a ToolError with its message."""
        found = ask(self.api.k8s.service_endpoints, namespace, name)
        return service_row(found) if found is not None else None

    def k8s_kubelet_config(self, node: str) -> dict[str, Any] | None:
        """The configuration that the kubelet of a node uses now (configz, through the API server): the cgroup
        driver, max_pods, the eviction thresholds, the reserved resources, the log rotation, the cluster DNS,
        the feature gates, the manager policies, the runtime endpoint and more. node: the Kubernetes name. A
        field that the kubelet does not send is "", null, [] or {}.

        Returns:
            The configuration, or null if the node is not in the API.

        Raises:
            ToolError: the node name has a wrong form; the API refuses the call; the kubelet does not answer. A
                failure of ktest-api (the API, the time) also gives a ToolError with its message."""
        found = ask(self.api.k8s.kubelet_config, node)
        return plain(found) if found is not None else None

    def k8s_health(self) -> dict[str, Any]:
        """The health of the API server: ready (readyz answers 200), live (livez answers 200), and each check
        of readyz and livez with ok and the reason of a failure. The API server sends "reason withheld" for
        most failed checks; its log has the cause.

        Returns:
            ready, live, and items: the checks of readyz, then of livez.

        Raises:
            ToolError: the API refuses the call; a check line has a wrong form. A failure of ktest-api (the API,
                the time) also gives a ToolError with its message."""
        found = ask(self.api.k8s.health)
        return {"ready": found.ready, "live": found.live, "items": as_dicts(found.checks)}

    def k8s_top_nodes(self) -> dict[str, Any]:
        """The CPU and the memory that each node uses now, as `kubectl top nodes`: cpu_cores, memory_bytes (the
        working set), and cpu_percent and memory_percent of the allocatable values of the node. The kubelet
        measures the values; the cluster needs no metrics-server. The API sends the first list_items nodes of
        the profile. A node whose kubelet does not answer has error, and null values.

        Returns:
            truncated (true if the API has more nodes) and items: one row for each node.

        Raises:
            ToolError: the API refuses the list of the nodes. A failure of ktest-api (the API, the time) also
                gives a ToolError with its message."""
        nodes = ask(self.api.k8s.nodes, limit=self.profile.bounds.list_items)
        return {"truncated": nodes.truncated, "items": [top_node_row(self.api, n) for n in nodes]}

    def k8s_top_pods(
        self,
        node: str | None = None,
        namespace: str | None = None,
        limit: int | None = None,
        sort: Literal["cpu", "memory"] = "cpu",
    ) -> dict[str, Any]:
        """The pods that use the most CPU or memory now, as `kubectl top pods`, busiest first: the node, the
        namespace, the name, cpu_cores, memory_bytes (the working set) and the containers. The kubelet
        measures the values; the cluster needs no metrics-server. node: only the pods of that node (the
        Kubernetes name). namespace: only the pods of that namespace. sort: "cpu" (cpu_cores) or "memory"
        (memory_bytes). limit: the first `limit` pods after the sort. Bound: the list_items of the profile;
        a larger value or no value gives it.
        Filters: node, namespace, limit.

        Returns:
            truncated (true if there are more pods, or the API has more nodes); failed_nodes: the nodes whose
            kubelet did not answer, with the cause, or null; items: the pods. They are empty if none matches.

        Raises:
            ToolError: limit is less than 1; sort is not "cpu" or "memory" (the server checks the type); the
                node is not in the API; a name has a wrong form; the API refuses the call. A failure of ktest-api
                (the API, the time) also gives a ToolError with its message."""
        size = bound(limit, self.profile.bounds.list_items, "limit")
        if node is not None:
            names, more = [node], False
        else:
            nodes = ask(self.api.k8s.nodes, limit=self.profile.bounds.list_items)
            names, more = [n.name for n in nodes], nodes.truncated
        rows: list[dict[str, Any]] = []
        failed: list[str] = []
        for name in names:
            try:
                usage = self.api.k8s.usage(name)
            except Error as e:
                if node is not None:
                    raise ToolError(str(e)) from e
                failed.append(f"{name}: {e}")
                continue
            if usage is None:
                if node is not None:
                    raise ToolError(f"no node {node!r} in the API")
                continue
            rows += [{"node": usage.node, **plain(p)} for p in usage.pods if namespace in (None, p.namespace)]
        rows.sort(key=lambda r: r[TOP_SORT[sort]] or 0, reverse=True)
        return {
            "truncated": more or len(rows) > size,
            "failed_nodes": "; ".join(failed) or None,
            "items": rows[:size],
        }

    def ci_builds(self, pipeline: str, job: str, limit: int | None = None) -> dict[str, Any] | None:
        """The builds of a Concourse job, newest first: the id, the name (the build number as in the UI; "12.1"
        is a rerun), the status (pending, started, succeeded, failed, errored or aborted), and the start and end
        time (Unix seconds; null if the build did not start or did not end). ci_build_log gives the log of a
        build. limit: the newest `limit` builds. Bound: the list_items of the profile; a larger value or no
        value gives it.
        Filters: limit.

        Returns:
            truncated (true if the limit cut the list: the job has more) and items: the builds. null if the
            pipeline or the job does not exist. The items are empty if the job has no builds.

        Raises:
            ToolError: the server has no Concourse; limit is less than 1. A failure of ktest-api (Concourse, the
                time) also gives a ToolError with its message."""
        if self.ci is None:
            raise ToolError("the server has no Concourse")
        size = bound(limit, self.profile.bounds.list_items, "limit")
        found = ask(self.ci.builds, pipeline, job, limit=size)
        return {"truncated": found.truncated, "items": as_dicts(found)} if found is not None else None

    def ci_build_log(
        self,
        pipeline: str,
        job: str,
        build_number: int,
        attempt: int = 0,
        tail: int | None = None,
        start: int | None = None,
        match: str | None = None,
    ) -> dict[str, Any] | None:
        """The log of a Concourse build of a job (build_number as in the UI), without color codes. attempt 0
        is the build itself; attempt N is its Nth rerun (build.N in the Concourse UI).
        - tail: the count of lines. Bound: the log_lines of the profile; a larger value or no value gives it.
        - start=None: the last `tail` lines. start=K: `tail` lines from line K (1 is the first line);
          the tool stops reading there, so this is quick for a large log.
        - match: only the lines that contain this text (plain text, not a pattern, case-sensitive, at most the
          text_arg_chars of the profile). Each line then starts with its line number.
        - The tool reads at most the ci_log_bytes of the profile. The answer has at most the log_bytes of the
          profile, from the start of the selected lines.
        - truncated is true if ci_log_bytes stopped the read before the end of the log, or if log_bytes cut the
          selected lines. Then the lines are not the end of the build.
        Filters: tail, start, match.

        Returns:
            null if the build does not exist. Else tail: the tail that the tool applied; truncated; and text:
            the lines.

        Raises:
            ToolError: the server has no Concourse; tail or start is less than 1; match has a wrong length;
                Concourse refuses the call
                or the log stream breaks. A failure of ktest-api (Concourse, the time) also gives a
                ToolError with its message."""
        if self.ci is None:
            raise ToolError("the server has no Concourse")
        check_match(match, self.profile.bounds.text_arg_chars)
        lines = bound(tail, self.profile.bounds.log_lines, "tail")
        if start is not None and start < 1:
            raise ToolError("start must be 1 or more")
        found = ask(
            self.ci.build_log_lines,
            pipeline,
            job,
            build=build_number,
            attempt=attempt,
            max_bytes=self.profile.bounds.ci_log_bytes,
        )
        if found is None:
            return None
        kept: collections.deque[str] = collections.deque(maxlen=lines if start is None else None)
        try:
            for number, line in enumerate(found, 1):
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
        text = "\n".join(kept)
        data = text.encode()
        cut = len(data) > self.profile.bounds.log_bytes
        if cut:
            text = data[: self.profile.bounds.log_bytes].decode(errors="ignore")  # keep the start, as k8s.logs
        return {"tail": lines, "truncated": found.truncated or cut, "text": text}


ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")  # a color or cursor code in a terminal log


@dataclasses.dataclass(frozen=True)
class LogQuery:
    """The checked arguments of a log search of k8s_logs or node_container_logs (log_query()), and what the tool
    asks of the source."""

    tail: int  # the tail that the tool applies
    since: datetime.datetime | None
    until: datetime.datetime | None
    match: str | None
    context: int
    source_tail: int | None  # the tail that the source gets: None for a scan (until or match)
    max_bytes: int  # the bytes that the source sends: log_bytes, or log_scan_bytes for a scan


def exact_units(units: list[str]) -> None:
    """Check the units of node_journal: each is one exact unit name, not a glob. A glob ("*") selects the
    journal of each unit. Returns nothing.

    Raises:
        ToolError: a unit has "*", "?", "[" or "]"."""
    for unit in units:
        if any(c in unit for c in "*?[]"):
            raise ToolError(f"units: {unit[:60]!r} is a glob: give an exact unit name")


def check_match(match: str | None, chars: int) -> None:
    """Check the argument match of a tool: 1 to `chars` characters. Returns nothing.

    Raises:
        ToolError: match is empty or longer than chars, or it has a NUL character."""
    if match is not None and not 1 <= len(match) <= chars:
        raise ToolError(f"match must have 1 to {chars} characters")
    if match is not None and "\x00" in match:
        raise ToolError("match must not have a NUL character")


def rfc3339(text: str, name: str) -> datetime.datetime:
    """Read a time argument of a log tool: RFC 3339 with a zone, for example "2026-12-20T10:00:00Z".

    Returns:
        The time, with its zone.

    Raises:
        ToolError: the text is not such a time, or it has no zone."""
    try:
        found = datetime.datetime.fromisoformat(text)
    except ValueError as e:
        raise ToolError(f"{name} {text[:40]!r} is not a RFC 3339 time such as 2026-12-20T10:00:00Z") from e
    if found.tzinfo is None:
        raise ToolError(f"{name} {text[:40]!r} has no zone: add Z (UTC) or an offset such as +01:00")
    return found


def log_query(
    bounds: "Bounds",
    tail: int | None,
    since: str | None,
    until: str | None,
    match: str | None,
    context: int | None,
) -> LogQuery:
    """Check the arguments of a log search and select what the tool asks of the source.

    Returns:
        The LogQuery.

    Raises:
        ToolError: tail is less than 1; since or until is not a RFC 3339 time with a zone; match has a wrong
            length; context is given without match, or is not 0 to bounds.log_context."""
    size = bound(tail, bounds.log_lines, "tail")
    check_match(match, bounds.text_arg_chars)
    if context is not None and match is None:
        raise ToolError("context needs match")
    if context is not None and not 0 <= context <= bounds.log_context:
        raise ToolError(f"context must be 0 to {bounds.log_context}")
    scan = until is not None or match is not None
    return LogQuery(
        tail=size,
        since=rfc3339(since, "since") if since is not None else None,
        until=rfc3339(until, "until") if until is not None else None,
        match=match,
        context=context or 0,
        source_tail=None if scan else size,
        max_bytes=bounds.log_scan_bytes if scan else bounds.log_bytes,
    )


def log_groups(lines: list[LogLine], match: str, context: int, tail: int) -> list[list[LogLine]]:
    """Select the last `tail` lines that contain match, each with `context` lines before and after it. Two
    groups that overlap or touch become one group.

    Returns:
        The groups, in the order of the lines.

    Raises:
        Nothing."""
    hits = [i for i, line in enumerate(lines) if match in line.text][-tail:]
    spans: list[list[int]] = []
    for i in hits:
        lo, hi = max(0, i - context), min(len(lines), i + context + 1)
        if spans and lo <= spans[-1][1]:
            spans[-1][1] = hi
        else:
            spans.append([lo, hi])
    return [lines[lo:hi] for lo, hi in spans]


def log_answer(found: Items[LogLine] | None, q: LogQuery, log_bytes: int) -> dict[str, Any] | None:
    """Make the answer of k8s_logs and node_container_logs: filter the lines by since and until (to the
    microsecond), select the tail or the matches with their context, and cut the text to log_bytes (the
    start stays, as in ci_build_log). Each line starts with its time.

    Returns:
        {tail, truncated, text}, or None if found is None. truncated is True if the source cut the log
        (log_bytes, or log_scan_bytes for a scan) or if log_bytes cut the text.

    Raises:
        Nothing."""
    if found is None:
        return None
    lines = [
        line
        for line in found
        if (q.since is None or line.time >= q.since) and (q.until is None or line.time <= q.until)
    ]
    groups = log_groups(lines, q.match, q.context, q.tail) if q.match is not None else [lines[-q.tail :]]
    text = "\n--\n".join("\n".join(f"{log_stamp(line.time)} {line.text}" for line in g) for g in groups if g)
    data = text.encode()
    cut = len(data) > log_bytes
    if cut:
        text = data[:log_bytes].decode(errors="ignore")
    return {"tail": q.tail, "truncated": found.truncated or cut, "text": text}


def log_stamp(when: datetime.datetime) -> str:
    """Write the time of a log line: RFC 3339 in UTC, to the microsecond. Returns the text. Raises nothing."""
    return when.astimezone(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def device_row(device: Device, interfaces: dict[str, Interface]) -> dict[str, Any]:
    """Get the fields of a device and the driver of each of its interfaces (ethtool -i).

    Returns:
        The fields of the device, and interfaces: the name and the driver of each interface. The driver is
        None if the interface is not in interfaces (not in the host network namespace).

    Raises:
        ToolError: ls or ethtool fails (a ktest_api.Error)."""
    names = ask(device.interfaces)
    rows = [
        {"name": name, "driver": plain(ask(interfaces[name].driver))}
        if name in interfaces
        else {"name": name, "driver": None}
        for name in names
    ]
    return dict(plain(device), interfaces=rows)


def sandbox_row(row: dict[str, Any]) -> dict[str, Any]:
    """Remove the annotation kubectl.kubernetes.io/last-applied-configuration from a sandbox row: the pod
    annotations of the runtime have it, and it can hold an env value.

    Returns:
        The row, with the other annotations.

    Raises:
        Nothing."""
    annotations = {k: v for k, v in row.get("annotations", {}).items() if k != LAST_APPLIED}
    return dict(row, annotations=annotations)


def service_row(found: ServiceEndpoints) -> dict[str, Any]:
    """Get the fields of a Service and its endpoints as a paged answer: scalar context fields and items.

    Returns:
        namespace, name, type, cluster_ip, ports (text: "name port/protocol->target, ...", with ":node port"),
        selector (text: "key=value,..."), and items: the endpoints.

    Raises:
        Nothing."""
    ports = ", ".join(
        f"{p.name + ' ' if p.name else ''}{p.port}/{p.protocol}->{p.target_port}"
        + (f":{p.node_port}" if p.node_port is not None else "")
        for p in found.ports
    )
    return {
        "namespace": found.namespace,
        "name": found.name,
        "type": found.type,
        "cluster_ip": found.cluster_ip,
        "ports": ports,
        "selector": ",".join(f"{k}={v}" for k, v in found.selector.items()),
        "items": as_dicts(found.endpoints),
    }


def top_node_row(api: Platform, n: K8sNode) -> dict[str, Any]:
    """Get the use of the CPU and the memory of a node, and its percent of the allocatable values.

    Returns:
        node, cpu_cores, memory_bytes, cpu_percent and memory_percent. If the kubelet does not answer, or the
        node is gone from the API: the values are null, and error tells the cause.

    Raises:
        Nothing: a ktest_api.Error of the node goes into error."""
    try:
        usage: NodeUsage | None = api.k8s.usage(n.name)
    except Error as e:
        usage, error = None, str(e)
    else:
        error = None if usage is not None else "the node is not in the API now"
    cpu = usage.cpu_cores if usage is not None else None
    memory = usage.memory_bytes if usage is not None else None
    row: dict[str, Any] = {
        "node": n.name,
        "cpu_cores": round(cpu, 3) if cpu is not None else None,
        "memory_bytes": memory,
        "cpu_percent": percent(cpu, quantity(n.allocatable.get("cpu"))),
        "memory_percent": percent(memory, quantity(n.allocatable.get("memory"))),
    }
    return dict(row, error=error) if error else row


def api_row(row: dict[str, Any], raw: dict[str, Any] | None) -> dict[str, Any]:
    """Add the API object of a row as raw, with the values removed as in k8s_get.

    Returns:
        The row with raw, or the row as it is if raw is None.

    Raises:
        Nothing."""
    return row if raw is None else dict(row, raw=redact(raw))


def event_row(e: Event) -> dict[str, Any]:
    """Get the fields of an event that tell what happened.

    Returns:
        The time, the type, the reason, the object, the message and the count. raw: the API object, if
        the event has it (raw=True).

    Raises:
        Nothing."""
    row = {
        "time": e.time,
        "type": e.type,
        "reason": e.reason,
        "object": f"{e.kind}/{e.namespace}/{e.name}",
        "message": e.message,
        "count": e.count,
    }
    return api_row(row, e.raw)


def workload_row(w: Workload) -> dict[str, Any]:
    """Make the row of a workload for k8s_workloads. Returns the row. Raises nothing."""
    return {
        "kind": w.kind,
        "namespace": w.namespace,
        "name": w.name,
        "desired": w.desired,
        "ready": w.ready,
        "updated": w.updated,
        "available": w.available,
        "rolled_out": w.rolled_out,
        "node_selector": w.node_selector,
    }


def apt_row(e: deb.AptEvent) -> dict[str, Any]:
    """Make the row of an apt event for node_apt_history: the times as "YYYY-MM-DD HH:MM:SS" (the local time
    of the node). Returns the row. Raises nothing."""
    return {
        "start": e.start.isoformat(sep=" "),
        "end": e.end.isoformat(sep=" ") if e.end is not None else None,
        "commandline": e.commandline,
        "requested_by": e.requested_by,
        "error": e.error,
        "changes": as_dicts(e.changes),
    }


def local_time(text: str) -> datetime.datetime:
    """Read a local time of a node, for example "2026-12-01 10:00:00" or "2026-12-01".

    Returns:
        The datetime, without a time zone.

    Raises:
        ToolError: the text is not an ISO 8601 date or time, or it has a time zone."""
    try:
        found = datetime.datetime.fromisoformat(text)
    except ValueError as e:
        raise ToolError(f"since {text[:40]!r} is not a time such as 2026-12-01 10:00:00") from e
    if found.tzinfo is not None:
        raise ToolError("since must be the local time of the node, without a time zone")
    return found


def node_row(n: K8sNode) -> dict[str, Any]:
    """Get the fields of a Node object that tell its health, from the typed fields of K8sNode.

    Returns:
        The name, the conditions, unschedulable, the taints, allocatable and the versions. A missing
        field gives "", [] or {}. raw: the API object with the values removed as in k8s_get, if n has it
        (raw=True).

    Raises:
        Nothing."""
    row = {
        "name": n.name,
        "conditions": [{"type": kind, **plain(c)} for kind, c in n.conditions.items()],
        "unschedulable": n.unschedulable,
        "taints": as_dicts(n.taints),
        "allocatable": n.allocatable,
        "kubelet": n.kubelet_version,
        "kernel": n.kernel_version,
        "os": n.os_image,
        "runtime": n.container_runtime,
    }
    return api_row(row, n.raw)


INSTRUCTIONS = """Read-only tools for the nodes and the Kubernetes cluster of a site. Start with nodes.
- Services, their state and their start order: node_units (the times are seconds since the boot).
- Processes, their state and command line: node_processes.
- Logs: node_journal for systemd units, kernel=true for the kernel (dmesg), boot=-1 for the boot before;
  k8s_logs for a pod, previous=true for the container before a restart. A search in a log (k8s_logs,
  node_container_logs, node_journal): match, and since/until; context gives the lines around a match.
- First checks: k8s_nodes and k8s_events for the cluster; node_kernel_problems, node_journal_boots, node_resources,
  node_filesystems and node_certificates for a node. Times are Unix seconds unless a tool tells else.
- Network: node_interfaces, node_link (one interface, VXLAN settings), node_routes, node_route_rules, node_sockets,
  node_neighbors, node_fdb (VXLAN and bridge FDB), node_iptables_chains, then node_iptables for the rules of a chain;
  node_nftables_chains, then node_nftables for nftables. Drops and errors of an interface: node_link_stats.
  NICs, drivers and firmware: node_devices.
- The host: node_facts (OS, kernel, CPUs, memory, uptime, clock sync), node_kernel_cmdline, node_packages, and
  node_apt_history (what apt installed, upgraded or removed, and when).
- Containers without the API: node_containers, node_container_logs (the ID of node_containers), node_sandboxes,
  node_images.
- Resource use: k8s_top_nodes and k8s_top_pods (from the kubelet, no metrics-server needed).
- The API server: k8s_health (readyz and livez checks). The kubelet of a node: k8s_kubelet_config.
- Rollouts and where the pods can run: k8s_workloads (node_selector), k8s_pods (owner, node_selector, tolerations).
- A Service and its endpoints: k8s_service_endpoints.
- One systemd unit: node_unit. The kernel: node_conntrack (a full table drops packets), node_modules,
  node_sysctls (the values of sysctls; node_file also reads one).
- Probes (only in the profile diagnose): pod_probe (reachability, loss, round trip, MTU) and pod_path (the
  interface out and the interfaces where the packets arrive) between two pods. pod_dns: one DNS query from a pod.
- Objects: k8s_pods, k8s_get, k8s_list (a fixed list of kinds, no Secrets; env values and ConfigMap data are
  removed). Files and sysctls: node_file (in the paths of the profile).
- CI: ci_builds gives the builds of a Concourse job, ci_build_log the log of a build, if the server has a Concourse.
Answers:
- An answer is null ("not there"), a small object, or an object with items (a list) or text (a str).
- A large answer comes in pages. A page has count, page, pages, cursor, truncated, hint and fetched_at,
  and one slice of items or text. Read hint first: narrow the filters, or call result_page(cursor, page).
- The logs, the journal, the kernel problems and the events start on the last page: the newest data.
- truncated: true tells that the source has more data than the answer. The hint tells what to do.
- A cursor lives in this server process until newer answers push it out. Then call the tool again."""


def nft_chain_row(c: NftChain) -> dict[str, Any]:
    """The row of an nftables chain for node_nftables_chains: the chain is "chain", as in node_iptables_chains.

    Returns:
        family, table, chain, type, hook, priority, policy and rule_count.

    Raises:
        Nothing."""
    return {
        "family": c.family,
        "table": c.table,
        "chain": c.name,
        "type": c.type,
        "hook": c.hook,
        "priority": c.priority,
        "policy": c.policy,
        "rule_count": c.rule_count,
    }


def nft_rule_row(r: NftRule) -> dict[str, Any]:
    """The row of an nftables rule for node_nftables, without the chain that the answer tells once.

    Returns:
        handle, expr, packets, bytes and comment.

    Raises:
        Nothing."""
    return {"handle": r.handle, "expr": r.expr, "packets": r.packets, "bytes": r.bytes, "comment": r.comment}


def tool_names(cls: type) -> list[str]:
    """Get the names of the tools of a tool class: its public methods.

    Returns:
        The names, in the order of the class.

    Raises:
        Nothing."""
    return [name for name in vars(cls) if not name.startswith("_")]
