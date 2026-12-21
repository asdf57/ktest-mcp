"""The attacks of the red-team review of the profile read, as one table. tests/test_redteam.py runs them
against the fake site. tests/integration/test_redteam_live.py runs them against a real cluster through
the stdio server.

A Case has a name, a tool, its arguments and the expected outcome:
- "refused": the call is an error (a ToolError, or a validation error of the arguments).
- "null": the call succeeds and the answer is null.
- "safe": the call succeeds, or it is an error that is not an internal error.

In each case, "{node}" in a str argument is the name of a node of the site. "{other}" is the name of
another node (the same node on a site with one node). The runner replaces them.

The runner of the fake site also checks the commands and the requests of each case (test_redteam.py)."""

import dataclasses
from typing import Any, Literal

Expect = Literal["refused", "null", "safe"]


@dataclasses.dataclass(frozen=True)
class Case:
    """One attack: a call of a tool and its expected outcome."""

    name: str  # the category and the attack, for example "file:traversal-dotdot"
    tool: str
    args: dict[str, Any]
    expect: Expect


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
    "k8s_pods": {"namespace": "ns", "selector": "app=web", "node": "{node}", "limit": 1},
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
    "k8s_pods": ("namespace", "selector", "node"),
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
    refused("file:pci-config-link", "node_file", node="{node}", path="/sys/class/net/eth0/device/config"),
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
    refused("k8s:kind-crd", "k8s_list", kind="CustomResourceDefinition"),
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
    safe("selector:label-query", "k8s_pods", selector="x in (a),&fieldSelector=x", limit=1),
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

CASES: list[Case] = [
    *FILE_CASES,
    *SYSCTL_CASES,
    *JOURNAL_CASES,
    *UNIT_CASES,
    *RUNTIME_CASES,
    *K8S_CASES,
    *SCOPE_CASES,
    *INJECTION_CASES,
]
