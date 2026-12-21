"""The tools: ReadTools (they change nothing). Each public method of a tool class is a tool.

A tool calls only methods of ktest-api that run a fixed command or a fixed API request. No tool calls
node.run() or netns.run(): ktest-api cannot judge an arbitrary command. tests/test_no_run.py fails if one does. The
Limits of the profile (ktest-api) refuse a kind, a path or a size; a tool passes the optional value of
the agent, and ktest-api uses the smaller of the value and the limit."""

import collections
import dataclasses
import re
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, ParamSpec, TypeVar

from mcp.server.mcpserver.exceptions import ToolError

from ktest_api import Error, Event, JSONError, K8sNode, Node, Platform, Table, concourse

from .limits import TEXT_LIMIT
from .redact import ReadKind, api_version, redact

if TYPE_CHECKING:
    from .profiles import Profile  # profiles.py imports this module for the tool classes

P = ParamSpec("P")
R = TypeVar("R")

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


def file_text(node: Node, path: str) -> str | None:
    """Read a file for a tool with node.file(). The read ends after the max_seconds of the profile.

    Returns:
        The text of the file, or None if the file does not exist.

    Raises:
        ToolError: node.file() raises a ktest_api.Error (for example Refused)."""
    found = ask(node.file, path)
    return found.text if found is not None else None


# The value of plain() for a value that is not plain data: the caller leaves it out.
SKIP = object()


def plain(value: Any, include_raw: bool = False) -> Any:
    """Convert a value to plain data for a tool result. The only serializer of the tools.

    - str, int, float, bool and None stay as they are.
    - A list or a tuple becomes a list. A dict keeps its str keys.
    - A dataclass becomes a dict of its fields. The field raw is left out, unless include_raw is True.
    - Each other value (a back-reference such as Interface.netns, a node or a client) is left out.

    Returns:
        The plain data, or SKIP if the value is not plain data.

    Raises:
        Nothing."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (list, tuple)):
        return [v for v in (plain(i, include_raw) for i in value) if v is not SKIP]
    if isinstance(value, dict):
        pairs = ((k, plain(v, include_raw)) for k, v in value.items() if isinstance(k, str))
        return {k: v for k, v in pairs if v is not SKIP}
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        fields = (f.name for f in dataclasses.fields(value) if f.name != "raw" or include_raw)
        pairs = ((name, plain(getattr(value, name), include_raw)) for name in fields)
        return {k: v for k, v in pairs if v is not SKIP}
    return SKIP


def as_dicts(items: list[Any], include_raw: bool = False) -> list[dict[str, Any]]:
    """Convert dataclass objects to plain dicts with plain(). include_raw keeps the field raw.

    Returns:
        One dict for each item, in the same order.

    Raises:
        Nothing."""
    return [plain(i, include_raw) for i in items]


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
        max_entries: int | None = None,
        include_raw: bool = False,
    ) -> dict[str, Any]:
        """The journal entries of a node. boot: 0 is the current boot, -1 the previous, null all boots.
        since/until: a journalctl time ("-10m", "2026-12-15 10:00:00"). text: only the entries whose
        message contains this text (literal, case-sensitive, at most 200 characters). priority: for
        example "err" or "0..3". kernel=true gives the kernel messages (as dmesg). t is the seconds
        since the boot. The node sends only the newest max_entries entries that match. The profile has a
        limit: a larger value or no value gives the limit. include_raw=true adds raw to each entry: all the
        fields of the journal entry (more data).

        Returns:
            matched (the count of entries that the node sent), truncated (true if the journal has more
            matching entries than the node sent) and the entries, oldest first. The entries are empty if
            nothing matches or the boot is not in the journal.

        Raises:
            ToolError: the node is not in the site; text has a wrong length; max_entries is less than 1; a unit,
                a priority or a time has a wrong form. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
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
            limit=max_entries,
            raw=include_raw,
        )
        return {"matched": j.matched, "truncated": j.truncated, "entries": as_dicts(j.entries, include_raw)}

    def node_file(self, node: str, path: str) -> dict[str, Any]:
        """The content of a file on a node. A sysctl is also a file.
        - The path must be absolute and match an allowed path of the profile (for example /etc/hosts,
          /var/log/*, /proc/sys/net/ipv4/ip_forward, /sys/class/net/*). The real path of a symlink must also match.
        - The tool reads as the SSH user, without sudo.
        - The answer has at most the max_file_bytes of the profile. truncated tells if the file is longer.
        - A read that does not end in the max_seconds of the profile (a FIFO) fails.

        Returns:
            exists=false if the file does not exist. Else exists=true, truncated and the content.

        Raises:
            ToolError: the node is not in the site; the profile refuses the path or its real path; the node
                refuses the read (permission denied); the path is not a file that head can read. A failure
                of ktest-api (SSH, the time) also gives a ToolError with its message."""
        found = ask(self._node(node).file, path)
        if found is None:
            return {"exists": False}
        return {"exists": True, "truncated": found.truncated, "content": found.text}

    def node_processes(self, node: str, name: str = "", include_raw: bool = False) -> list[dict[str, Any]]:
        """The processes on a node whose command name contains name (literal; empty: all). Each has
        its state as the STAT column of ps (R, S, D, Z, ...), its age in seconds and its command line.
        include_raw=true adds raw to each object: what the node or the API sent.

        Returns:
            The processes. The list is empty if no process matches.

        Raises:
            ToolError: the node is not in the site; name has more than 200 characters. A failure of ktest-api
                (SSH, a command, the API, the time) also gives a ToolError with its message."""
        if len(name) > TEXT_LIMIT:
            raise ToolError(f"name must have at most {TEXT_LIMIT} characters")
        return as_dicts(ask(self._node(node).processes, re.escape(name), raw=include_raw), include_raw)

    def node_packages(self, node: str, pattern: str = "*", include_raw: bool = False) -> list[dict[str, Any]]:
        """The dpkg packages on a node whose names match pattern: a package name with the glob
        characters *, ? and [...], for example "kube*". include_raw=true adds raw to each object: what the
        node or the API sent.

        Returns:
            The packages. The list is empty if none matches.

        Raises:
            ToolError: the node is not in the site; the pattern has a wrong form. A failure of ktest-api (SSH,
                a command, the API, the time) also gives a ToolError with its message."""
        return as_dicts(ask(self._node(node).dpkg.packages, pattern, raw=include_raw), include_raw)

    def node_kernel_problems(
        self, node: str, boot: int | None = 0, keep: int | None = None, include_raw: bool = False
    ) -> dict[str, Any]:
        """A short form for common kernel problems: hung tasks, OOM kills, Oops and BUG, lockups,
        segfaults, disk I/O errors, a full conntrack table. boot: 0 is the current boot, -1 the previous,
        null all boots. For other messages, or the messages around one, use node_journal with kernel=true
        and since/until. keep: the answer holds only the first keep entries (default: each entry that the
        node sends); matched still counts each entry. The node sends only the newest entries, at most the
        max_entries of the profile. include_raw=true adds raw to each entry: all the fields of the journal
        entry (more data).

        Returns:
            matched (the count of entries that match), truncated (true if the journal has more matching
            entries than the answer holds) and the entries. The entries are empty if there is no problem.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        j = ask(self._node(node).journal.kernel_problems, boot=boot, keep=keep, raw=include_raw)
        return {"matched": j.matched, "truncated": j.truncated, "entries": as_dicts(j.entries, include_raw)}

    def node_journal_boots(self, node: str, include_raw: bool = False) -> list[dict[str, Any]]:
        """The boots in the journal of a node, oldest first. index is the boot for node_journal. The
        times of the first and last entry are Unix seconds; the last entry before a crash is the last
        sign of life. include_raw=true adds raw to each object: what the node or the API sent.

        Returns:
            The boots.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        return as_dicts(ask(self._node(node).journal.boots, raw=include_raw), include_raw)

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
        mem = ask(parse_meminfo, n.name, file_text(n, "/proc/meminfo") or "")
        load = ask(parse_loadavg, n.name, file_text(n, "/proc/loadavg") or "")
        keys = ("MemTotal", "MemAvailable", "Cached", "SwapTotal", "SwapFree")
        return {
            "memory_mib": {k: mem.get(k) for k in keys},
            "load": load,
            "cpus_online": (file_text(n, "/sys/devices/system/cpu/online") or "").strip(),
            "pressure": {x: file_text(n, f"/proc/pressure/{x}") for x in PRESSURE},
        }

    def node_filesystems(self, node: str, pseudo: bool = False, include_raw: bool = False) -> list[dict[str, Any]]:
        """The mounted filesystems of a node with their size, use and inodes, in bytes. By default it leaves
        out tmpfs, overlay and the other filesystems that use no disk. pseudo=true keeps them.
        include_raw=true adds raw to each object: what the node or the API sent.

        Returns:
            One row for each mount, with used_percent (0 if the size is 0).

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        found = ask(self._node(node).filesystems, raw=include_raw)
        return [
            dict(plain(f, include_raw), used_percent=round(100 * f.used / f.size) if f.size else 0)
            for f in found
            if pseudo or f.kind not in PSEUDO_FILESYSTEMS
        ]

    def node_certificates(self, node: str, include_raw: bool = False) -> list[dict[str, Any]]:
        """The Kubernetes certificates of a node (the exact paths of allowed_certificate_paths in the profile) with
        their end date and the days that are left. A path that does not exist on the node is not in the list. A
        pattern (with "*", "?" or "[") is not read: it only allows a real path. include_raw=true adds raw to
        each object: what the node or the API sent.

        Returns:
            The certificates. The list is empty if the node has none of the paths.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        n = self._node(node)
        now = time.time()
        found = []
        for path in self.profile.limits.allowed_certificate_paths or ():
            if any(c in path for c in "*?["):
                continue  # a pattern: it allows the real path of a symlink
            cert = ask(n.certificate, path, raw=include_raw)
            if cert is not None:
                found.append(dict(plain(cert, include_raw), days_left=int((cert.not_after - now) / 86400)))
        return found

    def node_iptables(
        self, node: str, table: Table = "filter", chain: str | None = None, max_rules: int = 500
    ) -> dict[str, Any]:
        """The IPv4 iptables rules of a node. table: filter, nat, mangle, raw or security. Without chain: each chain
        and its number of rules. With chain: the first max_rules rules of that chain.

        Returns:
            Without chain: the count of rules and the count for each chain. With chain: rules_total,
            truncated (true if the chain has more than max_rules rules) and the first max_rules rules.

        Raises:
            ToolError: the node is not in the site; max_rules is less than 1; the table has no such chain. A
                failure of ktest-api (SSH, a command, the API, the time) also gives a ToolError with its message."""
        if max_rules < 1:
            raise ToolError("max_rules must be 1 or more")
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
        return {
            "table": table,
            "chain": chain,
            "rules_total": len(rules),
            "truncated": len(rules) > max_rules,
            "rules": rules[:max_rules],
        }

    def node_containers(self, node: str, state: str | None = None, include_raw: bool = False) -> list[dict[str, Any]]:
        """The containers of the container runtime on a node, also the exited ones, oldest first.
        state: created, running, exited or unknown. It works also when the API server is down.
        include_raw=true adds raw to each object: what the node or the API sent.

        Returns:
            The containers. The list is empty if none matches.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        return as_dicts(ask(self._node(node).cri.containers, state=state, raw=include_raw), include_raw)

    def node_interfaces(self, node: str, include_raw: bool = False) -> list[dict[str, Any]]:
        """The network interfaces of a node: the name, the kind, the MTU, up or down, the addresses.
        include_raw=true adds raw to each object: what the node or the API sent.

        Returns:
            The interfaces.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        return as_dicts(ask(self._node(node).netns.interfaces, raw=include_raw), include_raw)

    def node_units(self, node: str, include_raw: bool = False) -> list[dict[str, Any]]:
        """The systemd units that started in the current boot of a node, in the order of their start,
        with their state, result and restarts. The times are seconds since the boot. include_raw=true adds
        raw to each unit: all the properties of systemctl show (about 10 KB for each unit).

        Returns:
            The units.

        Raises:
            ToolError: the node is not in the site. A failure of ktest-api (SSH, a command, the API, the time)
                also gives a ToolError with its message."""
        return as_dicts(ask(self._node(node).systemd.unit_timeline, raw=include_raw), include_raw)

    def k8s_get(self, kind: ReadKind, name: str, namespace: str | None = None) -> dict[str, Any] | None:
        """One Kubernetes object of a kind in the list (no Secret). The tool removes the values that can hold
        a secret: env values, probe httpHeaders values, the data of a ConfigMap and the parameters of a
        StorageClass (the keys stay), and the last-applied annotation.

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
        max_items: int | None = None,
    ) -> dict[str, Any]:
        """The Kubernetes objects of a kind in the list (no Secret), in one namespace or in all namespaces:
        the first max_items (the API sends only these). The values are removed as in k8s_get. The profile
        has a limit: a larger value or no value gives the limit.

        Returns:
            truncated (true if the limit cut the list: the API has more) and the items.
            The items are empty if none matches.

        Raises:
            ToolError: the profile does not read the kind; max_items is less than 1; the API does not know the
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
            limit=max_items,
        )
        return {"truncated": found.truncated, "items": [redact(i) for i in found]}

    def k8s_logs(
        self, namespace: str, pod: str, container: str | None = None, tail: int = 2000, previous: bool = False
    ) -> dict[str, Any] | None:
        """The log of a container of a pod: the last `tail` lines, at most the max_log_bytes of the profile
        (the API cuts the rest). previous=true gives the log of the container before its last restart.

        Returns:
            truncated (true if the log is longer than max_log_bytes) and the log. null if the pod or the
            container does not exist, or (previous=true) if the container has no earlier run.

        Raises:
            ToolError: tail is less than 1; a name has a wrong form; the API refuses the call. A failure of
                ktest-api (the API, the time) also gives a ToolError with its message."""
        if tail < 1:
            raise ToolError("tail must be 1 or more")
        found = ask(self.api.k8s.logs, namespace, pod, container=container, tail=tail, previous=previous)
        return {"truncated": found.truncated, "log": found.text} if found is not None else None

    def k8s_events(
        self,
        namespace: str | None = None,
        object_name: str | None = None,
        warnings_only: bool = False,
        max_items: int | None = None,
        include_raw: bool = False,
    ) -> dict[str, Any]:
        """The Kubernetes events: the reason why a pod does not start, is killed or restarts. namespace:
        null for all namespaces. object_name: only the events of that object. The API sends only the
        first max_items events, in its own order, not the oldest. The tool sorts them, oldest first. The
        profile has a limit: a larger value or no value gives the limit. include_raw=true adds raw to each
        item: the API object, with the values removed as in k8s_get.

        Returns:
            truncated (true if the limit cut the list: the API has more) and the items.
            The items are empty if none matches.

        Raises:
            ToolError: max_items is less than 1; a name has a wrong form; the API refuses the call. A failure
                of ktest-api (the API, the time) also gives a ToolError with its message."""
        events = ask(
            self.api.k8s.events,
            namespace=namespace,
            object_name=object_name,
            warnings_only=warnings_only,
            limit=max_items,
            raw=include_raw,
        )
        return {"truncated": events.truncated, "items": [event_row(e) for e in events]}

    def k8s_nodes(self, max_items: int | None = None, include_raw: bool = False) -> dict[str, Any]:
        """The nodes as the API sees them: the conditions (Ready, MemoryPressure, DiskPressure, ...),
        the taints, if they are cordoned, the allocatable resources and the versions. The API sends only
        the first max_items nodes. The profile has a limit: a larger value or no value gives the limit.
        include_raw=true adds raw to each item: the API object, with the values removed as in k8s_get.

        Returns:
            truncated (true if the limit cut the list: the API has more) and one item for
            each node.

        Raises:
            ToolError: max_items is less than 1; the API refuses the call. A failure of ktest-api (the
                API, the time) also gives a ToolError with its message."""
        nodes = ask(self.api.k8s.nodes, limit=max_items, raw=True)  # node_row reads .raw
        return {"truncated": nodes.truncated, "items": [node_row(n, include_raw) for n in nodes]}

    def k8s_pods(
        self,
        namespace: str | None = None,
        selector: str | None = None,
        node: str | None = None,
        max_items: int | None = None,
        include_raw: bool = False,
    ) -> dict[str, Any]:
        """The pods, with the state as the STATUS column of kubectl, ready, restarts and the node. The API
        sends only the first max_items pods. The profile has a limit: a larger value or no value gives the
        limit. include_raw=true adds raw to each item: the API object, with the values removed as in k8s_get.

        Returns:
            truncated (true if the limit cut the list: the API has more) and the items.
            The items are empty if none matches.

        Raises:
            ToolError: max_items is less than 1; a namespace, a selector or a node name has a wrong form; the
                API refuses the call. A failure of ktest-api (the API, the time) also gives a
                ToolError with its message."""
        pods = ask(
            self.api.k8s.pods, namespace=namespace, selector=selector, node=node, limit=max_items, raw=include_raw
        )
        return {"truncated": pods.truncated, "items": [api_row(plain(p), p.raw) for p in pods]}

    def ci_build_log(
        self,
        pipeline: str,
        job: str,
        build_number: int,
        attempt: int = 0,
        lines: int = 2000,
        start: int | None = None,
        match: str | None = None,
    ) -> dict[str, Any]:
        """The log of a Concourse build of a job (build_number as in the UI), without color codes. attempt 0
        is the build itself; attempt N is its Nth rerun (build.N in the Concourse UI).
        - start=None: the last `lines` lines. start=K: `lines` lines from line K (1 is the first line);
          the tool stops reading there, so this is quick for a large log.
        - match: only the lines that contain this text (plain text, not a pattern). Each line then starts
          with its line number.
        The tool reads at most the ci_log_bytes of the profile; "truncated" is then true. "read" is the number of lines
        read. When truncated is true, the lines are the end of the part read (the first ci_log_bytes of the
        stream), not the end of the build.

        Returns:
            found=false if the build does not exist. Else found=true, read, truncated and the log.

        Raises:
            ToolError: the server has no Concourse; lines or start is less than 1; Concourse refuses the call
                or the log stream breaks. A failure of ktest-api (Concourse, the time) also gives a
                ToolError with its message."""
        if self.ci is None:
            raise ToolError("the server has no Concourse")
        if lines < 1:
            raise ToolError("lines must be 1 or more")
        if start is not None and start < 1:
            raise ToolError("start must be 1 or more")
        found = ask(
            self.ci.build_log_lines,
            pipeline,
            job,
            build=build_number,
            attempt=attempt,
            max_bytes=self.profile.ci_log_bytes,
        )
        if found is None:
            return {"found": False}
        kept: collections.deque[str] = collections.deque(maxlen=lines if start is None else None)
        size, number, truncated = 0, 0, False
        try:
            for number, line in enumerate(found, 1):
                size += len(line.encode()) + 1
                truncated = size >= self.profile.ci_log_bytes  # ktest-api stops after the line that reaches it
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


def node_row(n: K8sNode, include_raw: bool = False) -> dict[str, Any]:
    """Get the fields of a Node object that tell its health. The typed fields come from K8sNode; the
    reason and the time of each condition and the OS image come from .raw (K8sNode does not have them).
    Get n from k8s.nodes(raw=True).

    Returns:
        The name, the conditions, unschedulable, the taints, allocatable and the versions. A missing
        field gives "", [] or {}. include_raw adds raw: the API object, with the values removed as in
        k8s_get.

    Raises:
        Nothing."""
    status = (n.raw or {}).get("status") or {}
    raw_conditions = {c.get("type"): c for c in status.get("conditions") or [] if isinstance(c, dict)}
    row = {
        "name": n.name,
        "conditions": [
            {
                "type": kind,
                "status": state,
                "reason": (raw_conditions.get(kind) or {}).get("reason") or "",
                "lastTransitionTime": (raw_conditions.get(kind) or {}).get("lastTransitionTime") or "",
            }
            for kind, state in n.conditions.items()
        ],
        "unschedulable": n.unschedulable,
        "taints": as_dicts(n.taints),
        "allocatable": n.allocatable,
        "kubelet": n.kubelet_version,
        "kernel": n.kernel_version,
        "os": (status.get("nodeInfo") or {}).get("osImage") or "",
        "runtime": n.container_runtime,
    }
    return api_row(row, n.raw if include_raw else None)


INSTRUCTIONS = """Read-only tools for the nodes and the Kubernetes cluster of a site. Start with nodes.
- Services, their state and their start order: node_units (the times are seconds since the boot).
- Processes, their state and command line: node_processes.
- Logs: node_journal for systemd units, kernel=true for the kernel (dmesg), boot=-1 for the boot before;
  k8s_logs for a pod, previous=true for the container before a restart.
- First checks: k8s_nodes and k8s_events for the cluster; node_kernel_problems, node_journal_boots, node_resources,
  node_filesystems and node_certificates for a node. Times are Unix seconds unless a tool tells else.
- Network: node_interfaces, node_iptables. Containers without the API: node_containers.
- Objects: k8s_pods, k8s_get, k8s_list (a fixed list of kinds, no Secrets; env values and ConfigMap data are
  removed). Files and sysctls: node_file (in the paths of the profile).
- CI: ci_build_log gives the log of a Concourse build, if the server has a Concourse."""


def tool_names(cls: type) -> list[str]:
    """Get the names of the tools of a tool class: its public methods.

    Returns:
        The names, in the order of the class.

    Raises:
        Nothing."""
    return [name for name in vars(cls) if not name.startswith("_")]
