"""The rows of the tools: each function makes the JSON row of one ktest-api object."""

import datetime
from typing import Any

from ktest_api import (
    Device,
    Error,
    Event,
    FileContent,
    Interface,
    K8sNode,
    NftChain,
    NftRule,
    NodeUsage,
    Platform,
    Pod,
    ProbeResult,
    ServiceEndpoints,
    Workload,
    deb,
)
from mcp.server.mcpserver.exceptions import ToolError

from .filters import Filter, filtered
from .filters.k8s import LAST_APPLIED
from .utils import as_dicts, ask, percent, plain, quantity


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


def api_row(row: dict[str, Any], raw: dict[str, Any] | None, filters: tuple[Filter, ...]) -> dict[str, Any]:
    """Add the API object of a row as raw, after the filters of the profile, as in k8s_get.

    Returns:
        The row with raw, or the row as it is if raw is None.

    Raises:
        Nothing."""
    return row if raw is None else dict(row, raw=filtered(filters, "k8s_object", raw))


def file_row(found: FileContent, filters: tuple[Filter, ...]) -> dict[str, Any]:
    """Make the answer of node_file and node_file_sudo: the file after the filters of the profile. The
    filters get path, text and truncated. The path is the path that the agent gave (FileContent.path).

    Returns:
        truncated and text. The answer has no path.

    Raises:
        Nothing."""
    data = {"path": found.path, "text": found.text, "truncated": found.truncated}
    out = filtered(filters, "file", data)
    return {"truncated": out["truncated"], "text": out["text"]}


def event_row(e: Event, filters: tuple[Filter, ...]) -> dict[str, Any]:
    """Get the fields of an event that tell what happened. filters are the filters of the profile.

    Returns:
        The time, the type, the reason, the object, the message and the count. raw: the API object as in
        api_row(), if the event has it (raw=True).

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
    return api_row(row, e.raw, filters)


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


def node_row(n: K8sNode, filters: tuple[Filter, ...]) -> dict[str, Any]:
    """Get the fields of a Node object that tell its health, from the typed fields of K8sNode. filters are
    the filters of the profile.

    Returns:
        The name, the conditions, unschedulable, the taints, allocatable and the versions. A missing
        field gives "", [] or {}. raw: the API object as in api_row(), if n has it (raw=True).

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
    return api_row(row, n.raw, filters)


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


def probe_row(source: Pod, target: Pod, address: str, result: ProbeResult) -> dict[str, Any]:
    """Get the fields of a probe: the two pods and their nodes, the address, and the measurement.

    Returns:
        from, from_node, to, to_node, address, loss_percent, and the fields of the ProbeResult.

    Raises:
        Nothing."""
    loss = 100.0 * (result.sent - result.received) / result.sent if result.sent else 100.0
    return {
        "from": source.label,
        "from_node": source.node,
        "to": target.label,
        "to_node": target.node,
        "address": address,
        "loss_percent": loss,
        **plain(result),
    }
