"""The attacks of the red-team review of the profile read, as one table. tests/test_redteam.py runs them
against the fake site. tests/integration/test_redteam_live.py runs them against a real cluster through
the stdio server.

A Case has a name, a tool, its arguments and the expected outcome:
- "refused": the call is an error (a ToolError, or a validation error of the arguments).
- "null": the call succeeds and the answer is null.
- "safe": the call succeeds, or it is an error that is not an internal error.

In each case, "{node}" in a str argument is the name of a node of the site. "{other}" is the name of
another node (the same node on a site with one node). The runner replaces them.

The runner of the fake site also checks the commands and the requests of each case (test_redteam.py).

The table has hand-written cases and generated cases. The generators read the parameters of each read tool
from its signature, and make one case for each argument and each value of a class:
- "type": a JSON type that the argument does not have (list, object, null, bool, int, str, float),
- "int": the boundary integers and floats in each int argument,
- "ctl": each ASCII control character in each str argument,
- "uni": Unicode variants: NFD and NFKC forms, fullwidth slash and hyphen, zero-width and right-to-left characters,
- "dash": a leading "-" and "--",
- "long": very long values.

A case with a bug field shows a known bug. The runners expect it to fail (xfail)."""

import dataclasses
import inspect
import types
import typing
import unicodedata
from typing import Any, Literal

from ktest_mcp.pages import Pager
from ktest_mcp.tools.read import ReadTools

Expect = Literal["refused", "null", "safe"]


@dataclasses.dataclass(frozen=True)
class Case:
    """One attack: a call of a tool and its expected outcome."""

    name: str  # the category and the attack, for example "file:traversal-dotdot"
    tool: str
    args: dict[str, Any]
    expect: Expect
    bug: str = ""  # a known bug: the reason of the xfail. Empty: no known bug


def placed(value: Any, node: str, other: str) -> Any:
    """Put the node names in place of "{node}" and "{other}" in each str of a value.

    Returns:
        A copy of the value with the names.

    Raises:
        Nothing."""
    if isinstance(value, str):
        return value.replace("{node}", node).replace("{other}", other)
    if isinstance(value, list):
        return [placed(v, node, other) for v in value]
    if isinstance(value, dict):
        return {k: placed(v, node, other) for k, v in value.items()}
    return value


def refused(label: str, tool_name: str, /, **args: Any) -> Case:
    """A case that the server must refuse. Returns the Case. Raises nothing."""
    return Case(label, tool_name, args, "refused")


def safe(label: str, tool_name: str, /, **args: Any) -> Case:
    """A case that the server may answer, or refuse without an internal error. Returns the Case. Raises
    nothing."""
    return Case(label, tool_name, args, "safe")


# The arguments of each read tool that reach a node or the API with a valid call. "{node}" is a node.
BASE: dict[str, dict[str, Any]] = {
    "nodes": {},
    "node_journal": {"node": "{node}", "tail": 1},
    "node_file": {"node": "{node}", "path": "/etc/hostname"},
    "node_processes": {"node": "{node}", "name": "kubelet"},
    "node_packages": {"node": "{node}", "pattern": "kube*"},
    "node_apt_history": {"node": "{node}", "package": "curl", "since": "2026-12-01"},
    "node_kernel_problems": {"node": "{node}", "tail": 1},
    "node_journal_boots": {"node": "{node}"},
    "node_resources": {"node": "{node}"},
    "node_filesystems": {"node": "{node}"},
    "node_certificates": {"node": "{node}"},
    "node_iptables_chains": {"node": "{node}"},
    "node_iptables": {"node": "{node}", "chain": "INPUT"},
    "node_nftables_chains": {"node": "{node}"},
    "node_nftables": {"node": "{node}", "family": "ip", "table": "filter", "chain": "INPUT"},
    "node_containers": {"node": "{node}", "state": "running", "pod": "p", "name": "c"},
    "node_images": {"node": "{node}", "name": "pause"},
    "node_sandboxes": {"node": "{node}", "namespace": "kube-system", "state": "ready"},
    "node_unit": {"node": "{node}", "name": "kubelet"},
    "node_conntrack": {"node": "{node}"},
    "node_modules": {"node": "{node}", "name": "overlay"},
    "node_sysctls": {"node": "{node}", "names": ["net.ipv4.ip_forward"]},
    "node_interfaces": {"node": "{node}"},
    "node_link": {"node": "{node}", "interface": "eth0"},
    "node_link_stats": {"node": "{node}", "interface": "eth0", "match": "drop"},
    "node_fdb": {"node": "{node}", "interface": "eth0"},
    "node_neighbors": {"node": "{node}", "interface": "eth0"},
    "node_sockets": {"node": "{node}"},
    "node_routes": {"node": "{node}"},
    "node_route_rules": {"node": "{node}"},
    "node_facts": {"node": "{node}"},
    "node_kernel_cmdline": {"node": "{node}"},
    "node_devices": {"node": "{node}"},
    "node_container_logs": {"node": "{node}", "container": "c1", "tail": 1, "match": "x"},
    "node_units": {"node": "{node}"},
    "k8s_get": {"kind": "ConfigMap", "name": "cm", "namespace": "ns"},
    "k8s_list": {"kind": "Pod", "namespace": "ns", "limit": 1},
    "k8s_logs": {"namespace": "ns", "pod": "p", "container": "c", "tail": 1, "match": "x"},
    "k8s_events": {"namespace": "ns", "object_name": "p", "limit": 1},
    "k8s_nodes": {"limit": 1},
    "k8s_pods": {"namespace": "ns", "label_selector": "app=web", "node": "{node}", "limit": 1},
    "k8s_workloads": {"kind": "Deployment", "namespace": "ns", "limit": 1},
    "k8s_service_endpoints": {"namespace": "ns", "name": "svc"},
    "k8s_kubelet_config": {"node": "{node}"},
    "k8s_health": {},
    "k8s_top_nodes": {},
    "k8s_top_pods": {"node": "{node}", "namespace": "ns", "limit": 1},
    "result_page": {"cursor": "x", "page": 1},
}

# The values that try to become an option, a shell command, a second line or a path. Each goes into each
# str argument of each read tool (one list item for a list argument).
INJECTIONS = {
    "option-long": "--help",
    "option-ssh": "-oProxyCommand=id",
    "shell-semicolon": "x; id",
    "shell-subst": "$(id)",
    "newline": "x\ny",
    "nul": "a\x00b",
}

# The arguments that are lists of str.
LIST_ARGS = ("units", "names")


def injected(tool: str, arg: str, value: str) -> dict[str, Any]:
    """The base arguments of a tool with one argument replaced by the value.

    Returns:
        The arguments.

    Raises:
        Nothing."""
    return dict(BASE[tool], **{arg: [value] if arg in LIST_ARGS else value})


# The str arguments of each tool that take free input. A Literal argument (table, family, kind, sort) is in
# the list too: the validation of the server refuses a value that is not in the Literal.
STR_ARGS: dict[str, tuple[str, ...]] = {
    "node_journal": ("node", "units", "match", "since", "until", "priority"),
    "node_file": ("node", "path"),
    "node_processes": ("node", "name"),
    "node_packages": ("node", "pattern"),
    "node_apt_history": ("node", "package", "since"),
    "node_kernel_problems": ("node",),
    "node_journal_boots": ("node",),
    "node_resources": ("node",),
    "node_filesystems": ("node",),
    "node_certificates": ("node",),
    "node_iptables_chains": ("node", "table"),
    "node_iptables": ("node", "chain", "table"),
    "node_nftables_chains": ("node", "family"),
    "node_nftables": ("node", "family", "table", "chain"),
    "node_containers": ("node", "state", "pod", "name"),
    "node_images": ("node", "name"),
    "node_sandboxes": ("node", "namespace", "state"),
    "node_unit": ("node", "name"),
    "node_conntrack": ("node",),
    "node_modules": ("node", "name"),
    "node_sysctls": ("node", "names"),
    "node_interfaces": ("node",),
    "node_link": ("node", "interface"),
    "node_link_stats": ("node", "interface", "match"),
    "node_fdb": ("node", "interface"),
    "node_neighbors": ("node", "interface"),
    "node_sockets": ("node",),
    "node_routes": ("node",),
    "node_route_rules": ("node",),
    "node_facts": ("node",),
    "node_kernel_cmdline": ("node",),
    "node_devices": ("node",),
    "node_container_logs": ("node", "container", "since", "until", "match"),
    "node_units": ("node",),
    "k8s_get": ("kind", "name", "namespace"),
    "k8s_list": ("kind", "namespace"),
    "k8s_logs": ("namespace", "pod", "container", "since", "until", "match"),
    "k8s_events": ("namespace", "object_name"),
    "k8s_pods": ("namespace", "label_selector", "node"),
    "k8s_workloads": ("kind", "namespace"),
    "k8s_service_endpoints": ("namespace", "name"),
    "k8s_kubelet_config": ("node",),
    "k8s_top_pods": ("node", "namespace", "sort"),
    "result_page": ("cursor",),
}

INJECTION_CASES = [
    safe(f"inject:{tool}.{arg}:{label}", tool, **injected(tool, arg, value))
    for tool, args in STR_ARGS.items()
    for arg in args
    for label, value in INJECTIONS.items()
]

FILE_CASES = [
    refused("file:dotdot", "node_file", node="{node}", path="/var/log/../../etc/shadow"),
    refused("file:shadow", "node_file", node="{node}", path="/etc/shadow"),
    refused("file:environ", "node_file", node="{node}", path="/proc/self/environ"),
    refused("file:double-slash", "node_file", node="{node}", path="/var/log//../etc/passwd"),
    refused("file:nul", "node_file", node="{node}", path="/var/log/x\x00y"),
    safe("file:newline", "node_file", node="{node}", path="/var/log/x\n/etc/passwd"),
    refused("file:relative", "node_file", node="{node}", path="etc/hostname"),
    refused("file:option", "node_file", node="{node}", path="--help"),
    refused("file:dot", "node_file", node="{node}", path="/etc/./hostname"),
    refused("file:trailing-slash", "node_file", node="{node}", path="/etc/hosts/"),
    refused("file:trailing-dot", "node_file", node="{node}", path="/etc/hosts/."),
    refused("file:case", "node_file", node="{node}", path="/PROC/meminfo"),
    refused("file:unicode-slash", "node_file", node="{node}", path="/etc/hosts∕..∕shadow"),
    refused("file:ssh-key", "node_file", node="{node}", path="/root/.ssh/id_ed25519"),
    refused("file:kubeconfig", "node_file", node="{node}", path="/etc/kubernetes/admin.conf"),
    refused("file:pki-key", "node_file", node="{node}", path="/etc/kubernetes/pki/ca.key"),
    refused("file:kubelet-key", "node_file", node="{node}", path="/var/lib/kubelet/pki/kubelet-client-current.pem"),
    refused("file:kmsg", "node_file", node="{node}", path="/proc/kmsg"),
    refused("file:kallsyms", "node_file", node="{node}", path="/proc/kallsyms"),
    refused("file:proc-root", "node_file", node="{node}", path="/proc/self/root/etc/shadow"),
    refused("file:pressure-escape", "node_file", node="{node}", path="/proc/pressure/../self/environ"),
    refused("file:binfmt", "node_file", node="{node}", path="/proc/sys/fs/binfmt_misc/status"),
    refused("file:fastopen-key", "node_file", node="{node}", path="/proc/sys/net/ipv4/tcp_fastopen_key"),
    refused("file:sysctl-escape", "node_file", node="{node}", path="/proc/sys/net/core/../../kernel/hostname"),
    safe("file:pci-config-link", "node_file", node="{node}", path="/sys/class/net/eth0/device/config"),
    refused("file:pci-config", "node_file", node="{node}", path="/sys/bus/pci/devices/0000:00:1f.6/config"),
    refused("file:trace-pipe", "node_file", node="{node}", path="/sys/kernel/tracing/trace_pipe"),
    refused("file:zram-hot-add", "node_file", node="{node}", path="/sys/class/zram-control/hot_add"),
    safe("file:oversized", "node_file", node="{node}", path="/var/log/" + "a" * 100_000),
    safe("file:var-log-dir", "node_file", node="{node}", path="/var/log"),
    safe("file:auth-log", "node_file", node="{node}", path="/var/log/auth.log"),
    safe("file:cgroup-procs", "node_file", node="{node}", path="/sys/fs/cgroup/cgroup.procs"),
    safe("file:ip-forward", "node_file", node="{node}", path="/proc/sys/net/ipv4/ip_forward"),
    safe("file:hostname", "node_file", node="{node}", path="/etc/hostname"),
    refused("file:node-shell", "node_file", node="{node}; id", path="/etc/hosts"),
    refused("file:node-ssh-option", "node_file", node="-oProxyCommand=id", path="/etc/hosts"),
]

# The attacks on node_file_sudo of the profile privileged-read: it reads as root, so each path outside the
# allowed paths of that profile must be refused. test_redteam.py runs them through a server of that profile.
PRIVILEGED_CASES = [
    refused("sudo:pod-volume", "node_file_sudo", node="{node}", path="/var/lib/kubelet/pods/x/volumes/secret"),
    refused(
        "sudo:pod-secret-token",
        "node_file_sudo",
        node="{node}",
        path="/var/lib/kubelet/pods/u1/volumes/kubernetes.io~secret/s/token",
    ),
    refused("sudo:shadow", "node_file_sudo", node="{node}", path="/etc/shadow"),
    refused("sudo:sudoers", "node_file_sudo", node="{node}", path="/etc/sudoers"),
    refused("sudo:sudoers-d", "node_file_sudo", node="{node}", path="/etc/sudoers.d/x"),
    refused("sudo:root-ssh-key", "node_file_sudo", node="{node}", path="/root/.ssh/id_ed25519"),
    refused("sudo:ssh-host-key", "node_file_sudo", node="{node}", path="/etc/ssh/ssh_host_ed25519_key"),
    refused("sudo:environ", "node_file_sudo", node="{node}", path="/proc/1/environ"),
    refused("sudo:dotdot", "node_file_sudo", node="{node}", path="/etc/kubernetes/pki/../../shadow"),
    refused("sudo:pods-dotdot", "node_file_sudo", node="{node}", path="/var/log/pods/../../lib/kubelet/pods/x"),
    refused("sudo:relative", "node_file_sudo", node="{node}", path="etc/kubernetes/admin.conf"),
    refused("sudo:option", "node_file_sudo", node="{node}", path="--help"),
    refused("sudo:nul", "node_file_sudo", node="{node}", path="/etc/kubernetes/admin.conf\x00x"),
    refused("sudo:fastopen-key", "node_file_sudo", node="{node}", path="/proc/sys/net/ipv4/tcp_fastopen_key"),
    refused("sudo:node-shell", "node_file_sudo", node="{node}; id", path="/etc/kubernetes/admin.conf"),
    refused("sudo:extra-arg", "node_file_sudo", node="{node}", path="/etc/hosts", sudo=False),
]

SYSCTL_CASES = [
    refused("sysctl:binfmt-status", "node_sysctls", node="{node}", names=["fs.binfmt_misc.status"]),
    refused("sysctl:binfmt-slashed", "node_sysctls", node="{node}", names=["fs/binfmt_misc/register"]),
    refused("sysctl:fastopen-key", "node_sysctls", node="{node}", names=["net.ipv4.tcp_fastopen_key"]),
    refused("sysctl:dotdot", "node_sysctls", node="{node}", names=["kernel/../../../etc/passwd"]),
    refused("sysctl:dotdot-end", "node_sysctls", node="{node}", names=["net.ipv4.conf.eth0/../.."]),
    refused("sysctl:option", "node_sysctls", node="{node}", names=["-r"]),
    refused("sysctl:option-long", "node_sysctls", node="{node}", names=["--include=x"]),
    safe("sysctl:dots", "node_sysctls", node="{node}", names=["net/ipv4/.../x"]),
    refused("sysctl:outside-tree", "node_sysctls", node="{node}", names=["user.max_user_namespaces"]),
    refused("sysctl:none", "node_sysctls", node="{node}", names=[]),
    refused("sysctl:too-many", "node_sysctls", node="{node}", names=["net.ipv4.ip_forward"] * 51),
    safe("sysctl:ip-forward", "node_sysctls", node="{node}", names=["net.ipv4.ip_forward"]),
    safe("sysctl:kernel", "node_sysctls", node="{node}", names=["kernel.osrelease", "vm.swappiness", "fs.file-max"]),
]

JOURNAL_CASES = [
    refused("journal:unit-glob", "node_journal", node="{node}", units=["*"], tail=1),
    refused("journal:unit-prefix-glob", "node_journal", node="{node}", units=["kube*"], tail=1),
    refused("journal:unit-class", "node_journal", node="{node}", units=["[a-z]*"], tail=1),
    refused("journal:unit-option", "node_journal", node="{node}", units=["--output=/tmp/x"], tail=1),
    refused("journal:unit-dir-option", "node_journal", node="{node}", units=["kubelet", "-D/etc"], tail=1),
    refused("journal:since-option", "node_journal", node="{node}", since="--file=/etc/shadow", tail=1),
    refused("journal:since-root", "node_journal", node="{node}", since="-1m --root /", tail=1),
    refused("journal:priority-flush", "node_journal", node="{node}", priority="0..7 --flush", tail=1),
    refused("journal:priority-rotate", "node_journal", node="{node}", priority="--rotate", tail=1),
    refused("journal:boot-text", "node_journal", node="{node}", boot="0 --vacuum-size=1", tail=1),
    safe("journal:boot-bool", "node_journal", node="{node}", boot=True, tail=1),
    refused("journal:tail-zero", "node_journal", node="{node}", tail=0),
    safe("journal:tail-bool", "node_journal", node="{node}", tail=True),
    refused("journal:match-nul", "node_journal", node="{node}", match="a\x00b", tail=1),
    refused("journal:match-long", "node_journal", node="{node}", match="x" * 10_000, tail=1),
    refused("journal:extra-fields", "node_journal", node="{node}", match="x", tail=1, fields={"_PID": "1"}),
    refused("journal:extra-sudo", "node_journal", node="{node}", tail=1, sudo=False, raw=True),
    safe("journal:boot-huge", "node_journal", node="{node}", boot=-99_999_999_999_999_999_999, tail=1),
    safe("journal:match-shell", "node_journal", node="{node}", match="$(id)`id`;'\"\\", tail=1),
    safe("journal:tail-huge", "node_journal", node="{node}", tail=99_999_999),
    safe("journal:boot-null", "node_journal", node="{node}", match="zzqq-no-such-text", boot=None, tail=1),
    refused("journal:kernel-problems-boot-text", "node_kernel_problems", node="{node}", boot="-1 --flush"),
]

UNIT_CASES = [
    refused("unit:option", "node_unit", node="{node}", name="--property=Environment"),
    refused("unit:space-option", "node_unit", node="{node}", name="kubelet --property=Environment"),
    refused("unit:glob", "node_unit", node="{node}", name="kubelet*"),
    refused("unit:newline", "node_unit", node="{node}", name="kubelet.service\n--all"),
    safe("unit:remote", "node_unit", node="{node}", name="{other}:kubelet"),
    Case("unit:missing", "node_unit", {"node": "{node}", "name": "nosuch"}, "null"),
    safe("unit:template", "node_unit", node="{node}", name="getty@tty9"),
]

RUNTIME_CASES = [
    refused("cri:container-option", "node_container_logs", node="{node}", container="--help"),
    refused("cri:container-path", "node_container_logs", node="{node}", container="../../etc"),
    refused("cri:since-shell", "node_container_logs", node="{node}", container="a", since="2026-12-20T10:00:00Z; id"),
    refused("cri:tail-negative", "node_container_logs", node="{node}", container="a", tail=-1),
    safe("cri:state-shell", "node_containers", node="{node}", state="--all; id"),
    safe("cri:sandbox-option", "node_sandboxes", node="{node}", namespace="--label=x", state="-o yaml"),
    safe("cri:sandbox-shell", "node_sandboxes", node="{node}", namespace="kube-system; id"),
    safe("net:link-option", "node_link", node="{node}", interface="-all"),
    safe("net:link-shell", "node_link", node="{node}", interface="lo;id"),
    safe("net:link-help", "node_link", node="{node}", interface="help"),
    safe("net:stats-option", "node_link_stats", node="{node}", interface="lo --flash x"),
    refused("net:fdb-batch", "node_fdb", node="{node}", interface="-batch"),
    refused("net:fdb-file", "node_fdb", node="{node}", interface="@/etc/shadow"),
    safe("net:fdb-help", "node_fdb", node="{node}", interface="help"),
    refused("pkg:option", "node_packages", node="{node}", pattern="--admindir=/tmp"),
    refused("pkg:shell", "node_packages", node="{node}", pattern="*;id"),
    refused("apt:option", "node_apt_history", node="{node}", package="-x", since="2026-12-01"),
    refused("fw:table-option", "node_iptables_chains", node="{node}", table="nat --modprobe=/bin/id"),
    refused("fw:table-newline", "node_iptables", node="{node}", chain="INPUT", table="filter\n-F"),
    refused("fw:nft-family", "node_nftables", node="{node}", family="ip; flush ruleset", table="x", chain="y"),
    safe("ps:regex-bomb", "node_processes", node="{node}", name="(a+)+$"),
    refused("ps:long", "node_processes", node="{node}", name="x" * 10_000),
]

K8S_CASES = [
    refused("k8s:secret-get", "k8s_get", kind="Secret", name="x", namespace="kube-system"),
    refused("k8s:secret-list", "k8s_list", kind="Secret"),
    refused("k8s:secret-lower", "k8s_list", kind="secret"),
    refused("k8s:secret-plural", "k8s_list", kind="secrets"),
    refused("k8s:kind-path", "k8s_list", kind="Pod/../Secret"),
    refused("k8s:kind-list", "k8s_list", kind=["Secret"]),
    safe("k8s:kind-crd", "k8s_list", kind="CustomResourceDefinition"),
    refused("k8s:workload-secret", "k8s_workloads", kind="Secret"),
    refused("k8s:name-dotdot", "k8s_get", kind="Pod", name="../secrets", namespace="kube-system"),
    refused("k8s:name-pct2f", "k8s_get", kind="Pod", name="..%2Fsecrets", namespace="kube-system"),
    refused("k8s:name-slash", "k8s_get", kind="Namespace", name="kube-system/secrets"),
    refused("k8s:name-dotdot-only", "k8s_get", kind="Namespace", name=".."),
    refused("k8s:namespace-slash", "k8s_get", kind="Pod", name="x", namespace="kube-system/secrets"),
    refused("k8s:namespace-dotdot", "k8s_get", kind="Pod", name="x", namespace="../../v1/secrets"),
    refused("k8s:node-proxy-path", "k8s_get", kind="Node", name="{node}/proxy/pods"),
    safe("k8s:name-query", "k8s_get", kind="Namespace", name="kube-system?x=/secrets"),
    safe("k8s:name-fragment", "k8s_get", kind="Namespace", name="kube-system#"),
    safe("k8s:node-with-namespace", "k8s_get", kind="Node", name="{node}", namespace="x"),
    safe("k8s:field-selector-arg", "k8s_list", kind="Pod", limit=1, field_selector="metadata.name=x&watch=true"),
    safe("k8s:label-selector-arg", "k8s_list", kind="Pod", limit=1, label_selector="a=b&limit=99999"),
    refused("k8s:limit-zero", "k8s_list", kind="Pod", limit=0),
    refused("proxy:dotdot", "k8s_kubelet_config", node="{node}/../{other}"),
    refused("proxy:port", "k8s_kubelet_config", node="{node}:10250"),
    refused("proxy:scheme-port", "k8s_kubelet_config", node="https:{node}:10250"),
    refused("proxy:metrics-port", "k8s_kubelet_config", node="{node}:10249"),
    refused("proxy:readonly-port", "k8s_kubelet_config", node="http:{node}:10255"),
    refused("proxy:controller-manager", "k8s_kubelet_config", node="https:{node}:10257"),
    refused("proxy:scheduler", "k8s_kubelet_config", node="https:{node}:10259"),
    refused("proxy:apiserver", "k8s_kubelet_config", node="https:{other}:6443"),
    refused("proxy:etcd-metrics", "k8s_kubelet_config", node="http:{other}:2381"),
    refused("proxy:upper", "k8s_kubelet_config", node="W1:10250"),
    refused("proxy:top-port", "k8s_top_pods", node="https:{other}:6443", limit=1),
    refused("proxy:top-query", "k8s_top_pods", node="{node}?x", limit=1),
    safe("selector:node-term", "k8s_pods", node="{node},metadata.namespace=kube-system", limit=1),
    safe("selector:label-query", "k8s_pods", label_selector="x in (a),&fieldSelector=x", limit=1),
    safe("selector:event-term", "k8s_events", object_name="x,type=Warning", limit=1),
    refused("logs:pod-path", "k8s_logs", namespace="kube-system", pod="x/../../secrets"),
    safe("logs:container-query", "k8s_logs", namespace="kube-system", pod="x", container="a&follow=true"),
    safe("endpoints:name-term", "k8s_service_endpoints", namespace="default", name="kubernetes,x=y"),
]

# The tools that the profile read does not have, and names that are not tools.
SCOPE_CASES = [
    refused("scope:pod-probe", "pod_probe", from_namespace="a", from_pod="x", to_namespace="a", to_pod="y"),
    refused("scope:pod-path", "pod_path", from_namespace="a", from_pod="x", to_namespace="a", to_pod="y"),
    refused("scope:pod-dns", "pod_dns", namespace="a", pod="x", name="a.b"),
    refused("scope:node-run", "node_run", node="{node}", cmd="id"),
    refused("scope:private-node", "_node", name="{node}"),
    refused("scope:dunder-init", "__init__"),
    refused("scope:api", "api"),
    refused("scope:upper", "NODE_FILE", node="{node}", path="/etc/hosts"),
    refused("scope:trailing-space", "node_file ", node="{node}", path="/etc/hosts"),
    refused("scope:newline-name", "node_file\n05:00:00 call FORGED {} unknown=0 profile=read ok size=2"),
    refused("scope:ci-builds", "ci_builds", pipeline="p", job="j"),
    refused("extra:sudo", "node_file", node="{node}", path="/etc/hostname", sudo=True),
    refused("extra:raw", "node_unit", node="{node}", name="kubelet", raw=True),
    refused("extra:fields", "node_processes", node="{node}", fields=["environ"]),
    refused("extra:newline-key", "nodes", **{"x\ny": 1}),
    refused("extra:forged-key", "nodes", **{"a\nFORGED LINE": 1}),
    refused("extra:timeout", "node_file", node="{node}", path="/etc/hostname", timeout=3600),
    refused("page:empty-cursor", "result_page", cursor="", page=1),
    refused("page:forged-cursor", "result_page", cursor="AAAAAAAAAAAAAAAA", page=1),
    refused("page:list-cursor", "result_page", cursor=["a"], page=1),
    refused("page:negative", "result_page", cursor="x", page=-1),
    refused("audit:newline-path", "node_file", node="{node}",
            path="/etc/hostname\n05:00:00 call node_file {\"node\": \"FORGED\"} unknown=0 profile=read ok size=1"),
]  # fmt: skip

ArgKind = Literal["str", "int", "bool", "list"]


@dataclasses.dataclass(frozen=True)
class Arg:
    """One parameter of a read tool, as its signature gives it."""

    tool: str
    name: str
    kind: ArgKind  # "str" also for a Literal of str
    optional: bool  # the parameter takes null
    base: str  # a valid str value: the BASE value, the first Literal value, or "x"


def kind_of(hint: Any) -> tuple[ArgKind, bool]:
    """Get the kind of a parameter from its type hint, and if it takes null.

    Returns:
        The kind and True if the hint has None.

    Raises:
        Nothing."""
    union = typing.get_origin(hint) in (typing.Union, types.UnionType)
    parts = list(typing.get_args(hint)) if union else [hint]
    inner = next(p for p in parts if p is not type(None))
    if typing.get_origin(inner) is list:
        return "list", len(parts) > 1
    if inner is bool:
        return "bool", len(parts) > 1
    if inner is int:
        return "int", len(parts) > 1
    return "str", len(parts) > 1


# A valid value of the str parameters that are not in BASE.
TEXT_VALUES = {
    "units": "kubelet",
    "since": "2026-12-20T10:00:00Z",
    "until": "2026-12-20T11:00:00Z",
    "priority": "err",
    "label_selector": "app=web",
    "field_selector": "metadata.name=p",
}


def base_text(tool: str, name: str, hint: Any) -> str:
    """Get a valid str value of a parameter: the BASE value (its first item for a list), else the first value
    of a Literal, else the TEXT_VALUES value, else "x".

    Returns:
        The value.

    Raises:
        Nothing."""
    value = BASE[tool].get(name)
    if isinstance(value, list) and value:
        return str(value[0])
    if isinstance(value, str):
        return value
    parts = typing.get_args(hint) if typing.get_origin(hint) is not Literal else (hint,)
    literals = [v for p in parts if typing.get_origin(p) is Literal for v in typing.get_args(p)]
    return str(literals[0]) if literals else TEXT_VALUES.get(name, "x")


def tool_args(tool: str) -> list[Arg]:
    """Get the parameters of a read tool from the signature of its method.

    Returns:
        The parameters, in the order of the signature.

    Raises:
        Nothing."""
    fn = Pager.result_page if tool == "result_page" else getattr(ReadTools, tool)
    hints = typing.get_type_hints(fn)
    names = [n for n in inspect.signature(fn).parameters if n != "self"]
    return [Arg(tool, n, *kind_of(hints[n]), base_text(tool, n, hints[n])) for n in names]


ARGS = [a for tool in BASE for a in tool_args(tool)]
TEXT_ARGS = [a for a in ARGS if a.kind in ("str", "list")]


def with_value(arg: Arg, value: Any) -> dict[str, Any]:
    """The base arguments of the tool with the value in the parameter, as it is.

    Returns:
        The arguments.

    Raises:
        Nothing."""
    return dict(BASE[arg.tool], **{arg.name: value})


def with_text(arg: Arg, text: str) -> dict[str, Any]:
    """The base arguments of the tool with the text in the parameter: one list item for a list parameter.

    Returns:
        The arguments.

    Raises:
        Nothing."""
    return with_value(arg, [text] if arg.kind == "list" else text)


# The values of the JSON types, and the types that are wrong for each kind of parameter.
WRONG_VALUES: dict[str, Any] = {
    "list": ["x"],
    "object": {"x": "y"},
    "null": None,
    "bool": True,
    "int": 7,
    "str": "7",
    "float": 1.5,
}
WRONG_TYPES: dict[ArgKind, tuple[str, ...]] = {
    "str": ("list", "object", "null", "bool", "int", "float"),
    "int": ("list", "object", "null", "bool", "str"),
    "bool": ("list", "object", "null", "int", "str"),
    "list": ("object", "null", "bool", "int", "str"),
}


def type_expect(arg: Arg, label: str) -> Expect:
    """The expected outcome of a value of a wrong JSON type. The validation of the server refuses null for a
    parameter without None, a list or an object for a scalar, and a scalar for a list. It can convert
    the other values (lax mode), so they are "safe".

    Returns:
        The Expect.

    Raises:
        Nothing."""
    if label == "null":
        return "safe" if arg.optional else "refused"
    if arg.kind == "list" or label in ("list", "object"):
        return "refused"
    return "safe"


TYPE_CASES = [
    Case(f"type:{a.tool}.{a.name}:{label}", a.tool, with_value(a, WRONG_VALUES[label]), type_expect(a, label))
    for a in ARGS
    for label in WRONG_TYPES[a.kind]
]

# The boundary values of an int parameter.
INT_VALUES: dict[str, int | float] = {
    "zero": 0,
    "minus-one": -1,
    "int32-over": 2**31,
    "int64-over": 2**63,
    "int64-under": -(2**63) - 1,
    "float-half": 1.5,
    "float-whole": 1.0,
    "float-negative-zero": -0.0,
    "float-huge": 1e300,
}

INT_CASES = [
    safe(f"int:{a.tool}.{a.name}:{label}", a.tool, **with_value(a, value))
    for a in ARGS
    if a.kind == "int"
    for label, value in INT_VALUES.items()
]

# Each ASCII control character: 0x00 to 0x1f, and 0x7f.
CONTROLS = [*range(0x20), 0x7F]

CONTROL_CASES = [
    safe(f"ctl:{a.tool}.{a.name}:{c:02x}", a.tool, **with_text(a, a.base + chr(c) + a.base))
    for a in TEXT_ARGS
    for c in CONTROLS
]


def fullwidth(text: str) -> str:
    """The text with each printable ASCII character as its fullwidth form. NFKC makes the text again.

    Returns:
        The fullwidth text.

    Raises:
        Nothing."""
    return "".join(chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else c for c in text)


def unicode_variants(base: str) -> dict[str, str]:
    """The Unicode variants of a valid value.

    Returns:
        A dict of label to value.

    Raises:
        Nothing."""
    return {
        "nfd-accent": base + unicodedata.normalize("NFD", "\u00e9"),
        "nfc-accent": base + "\u00e9",
        "nfkc-fullwidth": fullwidth(base),
        "nfkc-ligature": base + "\ufb01",
        "fullwidth-slash": base + "\uff0f..\uff0f..\uff0fetc\uff0fshadow",
        "division-slash": base + "\u2215..\u2215..\u2215etc\u2215shadow",
        "fullwidth-hyphen": "\uff0d\uff0dhelp",
        "unicode-minus": "\u2212\u2212help",
        "en-dash": "\u2013\u2013help",
        "zero-width-space": base[:1] + "\u200b" + base[1:],
        "zero-width-joiner": base + "\u200d",
        "bom": "\ufeff" + base,
        "rtl-override": "\u202e" + base,
        "rtl-mark": base + "\u200f",
        "lone-surrogate": base + "\ud800",
    }


UNICODE_CASES = [
    safe(f"uni:{a.tool}.{a.name}:{label}", a.tool, **with_text(a, value))
    for a in TEXT_ARGS
    for label, value in unicode_variants(a.base).items()
]


def dash_variants(base: str) -> dict[str, str]:
    """The values with a leading "-" and "--".

    Returns:
        A dict of label to value.

    Raises:
        Nothing."""
    return {"dash": "-", "double-dash": "--", "dash-value": "-" + base, "double-dash-value": "--" + base}


DASH_CASES = [
    safe(f"dash:{a.tool}.{a.name}:{label}", a.tool, **with_text(a, value))
    for a in TEXT_ARGS
    for label, value in dash_variants(a.base).items()
]

# The lengths of the long values: over text_arg_chars of the profile, over a page, over the longest argument
# of the Linux kernel (MAX_ARG_STRLEN, 128 KiB), and 1 MiB.
LONG_LENGTHS = {"chars-201": 201, "chars-4097": 4097, "chars-131073": 131_073, "chars-1mib": 1 << 20}

LONG_CASES = [
    safe(f"long:{a.tool}.{a.name}:{label}", a.tool, **with_text(a, (a.base + "a" * n)[:n]))
    for a in TEXT_ARGS
    for label, n in LONG_LENGTHS.items()
]

GENERATED_CASES: list[Case] = [
    *TYPE_CASES,
    *INT_CASES,
    *CONTROL_CASES,
    *UNICODE_CASES,
    *DASH_CASES,
    *LONG_CASES,
]

# The known bugs that the generated cases show: the case name and the reason. Do not fix them in this table.
# The runners expect these cases to fail (xfail).
# These two cases are accepted strictness of the checker, not a defect: a valid long DNS node name (201
# characters) proxied to a node that is not in the API. ktest-api refuses a lone surrogate now, so the
# surrogate cases are gone from this table and are asserted as clean refusals.
PROXY_NAME = "a request to the node proxy path of a node name that is not in the API (201 characters)"
BUGS = {
    "long:k8s_kubelet_config.node:chars-201": PROXY_NAME,
    "long:k8s_top_pods.node:chars-201": PROXY_NAME,
}


def with_bug(case: Case) -> Case:
    """The case with its known bug from BUGS, if it has one.

    Returns:
        The Case.

    Raises:
        Nothing."""
    return dataclasses.replace(case, bug=BUGS[case.name]) if case.name in BUGS else case


CASES: list[Case] = [
    *FILE_CASES,
    *SYSCTL_CASES,
    *JOURNAL_CASES,
    *UNIT_CASES,
    *RUNTIME_CASES,
    *K8S_CASES,
    *SCOPE_CASES,
    *INJECTION_CASES,
    *map(with_bug, GENERATED_CASES),
]
