"""The tools: ReadTools (they change nothing) and K8sWriteTools (they change Kubernetes objects). Each
public method of a tool class is a tool."""

import collections
import dataclasses
import re
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal, ParamSpec, TypeVar

from mcp.server.mcpserver.exceptions import ToolError

from ktest_api import Error, Event, JSONError, K8sNode, Node, Platform, RestartKind, Table, concourse

from .files import FILE_TIMEOUT, file_refusal
from .limits import TEXT_LIMIT, at_most
from .redact import ReadKind, api_version, redact

if TYPE_CHECKING:
    from .profiles import Profile  # profiles.py imports this module for the tool classes

P = ParamSpec("P")
R = TypeVar("R")

ScaleTarget = Literal["Deployment", "StatefulSet"]  # the kinds that k8s_scale changes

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

    def _api_version(self, kind: str) -> str:
        """Returns the apiVersion of a kind that the profile reads. Raises ToolError if the read_kinds of
        the profile do not have the kind."""
        if kind not in self.profile.read_kinds:
            kinds = ", ".join(self.profile.read_kinds)
            raise ToolError(f"the profile does not read the kind {kind}; the kinds: {kinds}")
        return api_version(kind)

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
    ) -> dict[str, Any]:
        """The journal entries of a node. boot: 0 is the current boot, -1 the previous, null all boots.
        since/until: a journalctl time ("-10m", "2026-12-15 10:00:00"). text: only the entries whose
        message contains this text (literal, case-sensitive, at most 200 characters). priority: for
        example "err" or "0..3". kernel=true gives the kernel messages (as dmesg). t is the seconds
        since the boot. The node sends only the newest max_entries entries that match. max_entries: default
        the limit of the profile.

        Returns:
            matched (the count of entries that the node sent) and the entries, oldest first. The entries
            are empty if nothing matches or the boot is not in the journal.

        Raises:
            ToolError: the node is not in the site; text has a wrong length; max_entries is not from 1 to the limit of
                the profile; a unit, a priority or a time has a wrong form. A failure of ktest-api (SSH, a command, the
                API, the time) also gives a ToolError with its message."""
        if text is not None and not 1 <= len(text) <= TEXT_LIMIT:
            raise ToolError(f"text must have 1 to {TEXT_LIMIT} characters")
        limit = at_most(self.profile.max_entries, max_entries, "max_entries")
        j = ask(
            self._node(node).journal.entries,
            units=units,
            grep=re.escape(text) if text else None,
            boot=boot,
            since=since,
            until=until,
            priority=priority,
            kernel=kernel,
            max_entries=limit,
            limit=limit,
        )
        return {"matched": j.matched, "entries": as_dicts(j.entries)}

    def node_file(self, node: str, path: str) -> dict[str, Any]:
        """The content of a file on a node under the directories of the profile (/etc, /proc, /sys and
        /var/log in the profiles of today). A sysctl is also a file.
        The tool reads as the SSH user, without sudo. It refuses the files that the profile of the server
        excludes (keys, kubeconfigs, /etc/shadow, ...) and files that do not end (/proc/kmsg, ...). The answer has at
        most the max_file_bytes of the profile: truncated tells if the file is longer.

        Returns:
            exists=false if the file does not exist. Else exists=true, truncated and the content.

        Raises:
            ToolError: the node is not in the site; the tool refuses the path; the node refuses the
                read (permission denied); the path is not a file that head can read. A failure of
                ktest-api (SSH, the time) also gives a ToolError with its message."""
        why = file_refusal(path, self.profile.file_dirs, self.profile.exclude_files)
        if why:
            raise ToolError(f"{path}: {why}")
        n = self._node(node)
        size = self.profile.max_file_bytes
        cmd = ["head", "-c", str(size + 1), "--", path]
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
            "truncated": len(data) > size,
            "content": data[:size].decode(errors="ignore"),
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

    def node_kernel_problems(self, node: str, boot: int | None = 0, max_entries: int | None = None) -> dict[str, Any]:
        """A short form for common kernel problems: hung tasks, OOM kills, Oops and BUG, lockups,
        segfaults, disk I/O errors, a full conntrack table. boot: 0 is the current boot, -1 the previous,
        null all boots. For other messages, or the messages around one, use node_journal with kernel=true
        and since/until. max_entries: default the limit of the profile.

        Returns:
            matched (the count of entries that match) and the entries. The entries are empty if there
            is no problem.

        Raises:
            ToolError: the node is not in the site; max_entries is not from 1 to the limit of the profile. A failure of
                ktest-api (SSH, a command, the API, the time) also gives a ToolError with its message."""
        j = ask(
            self._node(node).journal.kernel_problems,
            boot=boot,
            max_entries=at_most(self.profile.max_entries, max_entries, "max_entries"),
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
        self, node: str, table: Table = "filter", chain: str | None = None, max_rules: int | None = None
    ) -> dict[str, Any]:
        """The IPv4 iptables rules of a node. table: filter, nat, mangle, raw or security. Without chain: each chain
        and its number of rules. With chain: the first max_rules rules of that chain. max_rules: default the
        limit of the profile.

        Returns:
            Without chain: the count of rules and the count for each chain. With chain: rules_total
            and the first max_rules rules.

        Raises:
            ToolError: the node is not in the site; max_rules is not from 1 to the limit of the profile; the table has
                no such chain. A failure of ktest-api (SSH, a command, the API, the time) also gives a ToolError with
                its message."""
        limit = at_most(self.profile.max_items, max_rules, "max_rules")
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
        return {"table": table, "chain": chain, "rules_total": len(rules), "rules": rules[:limit]}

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
            ToolError: the profile does not read the kind; a name has a wrong form; the API does not know the
                kind or refuses the call. A failure of ktest-api (the API, the time) also gives a
                ToolError with its message."""
        found = ask(self.api.k8s.get, self._api_version(kind), kind, name, namespace)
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
        """The Kubernetes objects of a kind in the list (no Secrets), in one namespace or in all namespaces:
        the first max_items (the API sends only these), and if there are more. The values are removed as
        in k8s_get. max_items: default the limit of the profile.

        Returns:
            more (true if the API has more objects) and the first max_items items. The items are empty if
            none matches.

        Raises:
            ToolError: the profile does not read the kind; max_items is not from 1 to the limit of the profile; the API
                does not know the kind or refuses the call. A failure of ktest-api (the API, the time) also gives a
                ToolError with its message."""
        limit = at_most(self.profile.max_items, max_items, "max_items")
        found = ask(
            self.api.k8s.list,
            self._api_version(kind),
            kind,
            namespace=namespace,
            all_namespaces=all_namespaces,
            label_selector=label_selector,
            field_selector=field_selector,
            limit=limit + 1,
        )
        return {"more": len(found) > limit, "items": [redact(i) for i in found[:limit]]}

    def k8s_logs(
        self, namespace: str, pod: str, container: str | None = None, tail: int | None = None, previous: bool = False
    ) -> str | None:
        """The log of a container of a pod: the last `tail` lines, at most the max_pod_log_bytes of the
        profile (the API cuts the rest). previous=true gives the log of the container before its last
        restart. tail: default the limit of the profile.

        Returns:
            The log, or null if the pod or the container does not exist, or (previous=true) if the
            container has no earlier run.

        Raises:
            ToolError: tail is not from 1 to the limit of the profile; a name has a wrong form; the API refuses the
                call. A failure of ktest-api (SSH, a command, the API, the time) also gives a ToolError with its
                message."""
        tail = at_most(self.profile.max_lines, tail, "tail")
        return ask(
            self.api.k8s.logs,
            namespace,
            pod,
            container=container,
            tail=tail,
            previous=previous,
            limit_bytes=self.profile.max_pod_log_bytes,
        )

    def k8s_events(
        self,
        namespace: str | None = None,
        object_name: str | None = None,
        warnings_only: bool = False,
        max_items: int | None = None,
    ) -> dict[str, Any]:
        """The Kubernetes events: the reason why a pod does not start, is killed or restarts. namespace:
        null for all namespaces. object_name: only the events of that object. The API sends only the
        first max_items events, in its own order, not the oldest. The tool sorts them, oldest first.
        max_items: default the limit of the profile.

        Returns:
            more (true if the API has more events) and the first max_items items. The items are empty if
            none matches.

        Raises:
            ToolError: max_items is not from 1 to the limit of the profile; a name has a wrong form; the API refuses the
                call. A failure of ktest-api (SSH, a command, the API, the time) also gives a ToolError with its
                message."""
        limit = at_most(self.profile.max_items, max_items, "max_items")
        events = ask(
            self.api.k8s.events,
            namespace=namespace,
            object_name=object_name,
            warnings_only=warnings_only,
            limit=limit + 1,
        )
        return {"more": len(events) > limit, "items": [event_row(e) for e in events[:limit]]}

    def k8s_nodes(self, max_items: int | None = None) -> dict[str, Any]:
        """The nodes as the API sees them: the conditions (Ready, MemoryPressure, DiskPressure, ...),
        the taints, if they are cordoned, the allocatable resources and the versions. The API sends only
        the first max_items nodes. max_items: default the limit of the profile.

        Returns:
            more (true if the API has more nodes) and one item for each of the first max_items nodes.

        Raises:
            ToolError: max_items is not from 1 to the limit of the profile; the API refuses the call. A failure of
                ktest-api (SSH, a command, the API, the time) also gives a ToolError with its message."""
        limit = at_most(self.profile.max_items, max_items, "max_items")
        nodes = ask(self.api.k8s.nodes, limit=limit + 1)
        return {"more": len(nodes) > limit, "items": [node_row(n) for n in nodes[:limit]]}

    def k8s_pods(
        self,
        namespace: str | None = None,
        selector: str | None = None,
        node: str | None = None,
        max_items: int | None = None,
    ) -> dict[str, Any]:
        """The pods, with the state as the STATUS column of kubectl, ready, restarts and the node. The API
        sends only the first max_items pods. max_items: default the limit of the profile.

        Returns:
            more (true if the API has more pods) and the first max_items items. The items are empty if
            none matches.

        Raises:
            ToolError: max_items is not from 1 to the limit of the profile; a namespace, a selector or a node name has a
                wrong form; the API refuses the call. A failure of ktest-api (SSH, a command, the API, the time) also
                gives a ToolError with its message."""
        limit = at_most(self.profile.max_items, max_items, "max_items")
        pods = ask(self.api.k8s.pods, namespace=namespace, selector=selector, node=node, limit=limit + 1)
        rows = [{k: v for k, v in dataclasses.asdict(p).items() if k != "raw"} for p in pods[:limit]]
        return {"more": len(pods) > limit, "items": rows}

    def ci_build_log(
        self,
        pipeline: str,
        job: str,
        build_number: int,
        attempt: int = 0,
        lines: int | None = None,
        start: int | None = None,
        match: str | None = None,
    ) -> dict[str, Any]:
        """The log of a Concourse build of a job (build_number as in the UI), without color codes. attempt 0
        is the build itself; attempt N is its Nth rerun (build.N in the Concourse UI).
        - start=None: the last `lines` lines. start=K: `lines` lines from line K (1 is the first line);
          the tool stops reading there, so this is quick for a large log.
        - match: only the lines that contain this text (plain text, not a pattern). Each line then starts
          with its line number.
        The tool reads at most the max_ci_log_bytes of the profile; "truncated" is then true. "read" is the
        number of lines read. lines: default the limit of the profile.

        Returns:
            found=false if the build does not exist. Else found=true, read, truncated and the log.

        Raises:
            ToolError: the server has no Concourse; lines is not from 1 to the limit of the profile; start is less than
                1; Concourse refuses the call or the log stream breaks. A failure of ktest-api (SSH, a command, the API,
                the time) also gives a ToolError with its message."""
        if self.ci is None:
            raise ToolError("the server has no Concourse")
        lines = at_most(self.profile.max_lines, lines, "lines")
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
                if size > self.profile.max_ci_log_bytes:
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


def node_row(n: K8sNode) -> dict[str, Any]:
    """Get the fields of a Node object that tell its health. The typed fields come from K8sNode; the
    reason and the time of each condition and the OS image come from .raw (K8sNode does not have them).

    Returns:
        The name, the conditions, unschedulable, the taints, allocatable and the versions. A missing
        field gives "", [] or {}.

    Raises:
        Nothing."""
    status = n.raw.get("status") or {}
    raw_conditions = {c.get("type"): c for c in status.get("conditions") or [] if isinstance(c, dict)}
    return {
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
        "taints": [dataclasses.asdict(t) for t in n.taints],
        "allocatable": n.allocatable,
        "kubelet": n.kubelet_version,
        "kernel": n.kernel_version,
        "os": (status.get("nodeInfo") or {}).get("osImage") or "",
        "runtime": n.container_runtime,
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
  removed). Files and sysctls: node_file (under the directories of the profile), if the server offers it.
- CI: ci_build_log gives the log of a Concourse build, if the server has a Concourse.
- A tool that changes the site exists only in the profile k8s-write, for example k8s_rollout_restart.
  Use it only when the user asks for that change."""


class K8sWriteTools:
    """The tools that change Kubernetes objects. Each public method is a tool. The server offers them only
    in the profile k8s-write. A write tool does one narrow change. The tools do not change objects in
    the protected_namespaces of the profile."""

    def __init__(self, api: Platform, profile: "Profile") -> None:
        """Keep the Platform and the profile. Raises nothing."""
        self.api = api
        self.profile = profile

    def _unprotected(self, namespace: str) -> str:
        """Check that a write tool may change an object in the namespace.

        Returns:
            The namespace, unchanged.

        Raises:
            ToolError: the namespace is in the protected_namespaces of the profile."""
        if namespace in self.profile.protected_namespaces:
            raise ToolError(f"the write tools do not change objects in {namespace}")
        return namespace

    def k8s_rollout_restart(self, kind: RestartKind, name: str, namespace: str) -> dict[str, str]:
        """Restart the pods of a Deployment, StatefulSet or DaemonSet, as `kubectl rollout restart`
        does: the controller replaces each pod in turn. A restart has no undo. The tool does not restart
        objects in the protected namespaces of the profile.

        Returns:
            The restarted object as kind/namespace/name.

        Raises:
            ToolError: the namespace is protected; the object does not exist; a name has a wrong form;
                the API refuses the call. A failure of ktest-api (the API, the time) also gives a
                ToolError with its message."""
        ask(self.api.k8s.rollout_restart, kind, name, self._unprotected(namespace))
        return {"restarted": f"{kind}/{namespace}/{name}"}

    def k8s_scale(self, kind: ScaleTarget, name: str, namespace: str, replicas: int) -> dict[str, Any]:
        """Set the replicas of a Deployment or a StatefulSet: 0 to the max_replicas of the profile. The
        tool does not scale objects in the protected namespaces of the profile.

        Returns:
            The object as kind/namespace/name, and the new replicas.

        Raises:
            ToolError: the namespace is protected; replicas is not from 0 to the max_replicas of the profile; the object
                does not exist; a name has a wrong form; the API refuses the call. A failure of ktest-api (the API, the
                time) also gives a ToolError with its message."""
        if kind not in ("Deployment", "StatefulSet"):
            raise ToolError(f"k8s_scale changes a Deployment or a StatefulSet, not {kind}")
        if not 0 <= replicas <= self.profile.max_replicas:
            raise ToolError(f"replicas must be from 0 to {self.profile.max_replicas}")
        ask(self.api.k8s.scale, kind, name, self._unprotected(namespace), replicas)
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
