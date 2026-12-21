"""A fake site for the tests: a fake API server and a fake ssh. Both record each call and answer it.
The Platform of the test is a real ktest_api.Platform: it reaches the fakes through its public
settings (the kubeconfig, the inventory) and the ssh program on PATH.

The fake ssh runs nothing. It records the remote command, and gives an empty output with exit code 0.
It answers some reads:
- `realpath -e -- <path>`: the path, a missing file, or a symlink (to a PCI device, or to a dated kubelet
  certificate).
- `head -c N -- <path>`: the text of the file, a refusal, a missing file, or a FIFO that blocks until the
  end of `timeout`. /etc/kubernetes/admin.conf is a kubeconfig with a client key and a token,
  /etc/kubernetes/bad.conf is not valid YAML, and /etc/kubernetes/pki/ca.key is a private key.
- two /proc files, the clock (date and /proc/uptime), `ip -j -d addr show` (eth0), `ip -j link show dev`
  (only eth0 exists), and openssl (no certificate).
- the commands of node.facts() (timesyncd does not run), and the commands of a probe from the pod env/p:
  its sandbox (crictl pods, inspectp with the DNS server 10.96.0.10), ip route get and ping. nsenter runs the
  command after "--".
- dig +yaml: a name that starts with "nothere." gives NXDOMAIN, the server 10.96.0.99 gives no reply (exit
  code 9), and another name gives NOERROR with the address 10.96.0.1.
- `grep -H ^ -- <files>`: the files of connection tracking and the sysctl ip_forward; another file is missing.
- `cat /proc/modules`, `crictl images`, and `systemctl show` of one unit (the unit nosuch is not found).
- `cat /proc/cmdline`, and the apt history: `find /var/log/apt ...` and `zcat -f -- <files>` (two events).

The fake ssh also answers `nft -j list ruleset` (the chains INPUT and KUBE-FIREWALL), `ip -j -s -s link` and
`ethtool -S`.

The fake API also has the stats summary and the configz of w1, readyz and livez (healthy), the Service ns/svc
with one EndpointSlice, and the Deployment ns/web."""

import http.server
import json
import os
import pathlib
import shlex
import shutil
import sys
import tempfile
import threading
import unittest
from typing import Any, override
from unittest import mock

import ktest_api
from ktest_api._ssh import PATH_PREFIX

from ktest_mcp.profiles import PROFILES

# The Kubernetes node of the fake cluster. It matches the inventory host w1 by its address.
NODE = {
    "metadata": {"name": "w1"},
    "status": {
        "addresses": [{"type": "InternalIP", "address": "10.0.0.1"}],
        "allocatable": {"cpu": "2", "memory": "2Gi"},
    },
}

# The stats summary of the kubelet of w1, at /api/v1/nodes/w1/proxy/stats/summary.
STATS = {
    "node": {
        "nodeName": "w1",
        "cpu": {"usageNanoCores": 500000000},
        "memory": {"workingSetBytes": 1073741824},
        "fs": {"usedBytes": 10, "capacityBytes": 100},
        "network": {"interfaces": [{"name": "eth0", "rxBytes": 1, "txBytes": 2}]},
    },
    "pods": [
        {
            "podRef": {"name": "p", "namespace": "env"},
            "cpu": {"usageNanoCores": 1000000},
            "memory": {"workingSetBytes": 2048},
            "containers": [{"name": "c", "cpu": {"usageNanoCores": 1000000}, "memory": {"workingSetBytes": 2048}}],
        },
        {"podRef": {"name": "q", "namespace": "kube-system"}, "cpu": {"usageNanoCores": 3000000}},
    ],
}

# The configz of the kubelet of w1, at /api/v1/nodes/w1/proxy/configz.
CONFIGZ = {"kubeletconfig": {"cgroupDriver": "systemd", "maxPods": 110, "evictionHard": {"memory.available": "100Mi"}}}

# The Service ns/svc, and its EndpointSlice with one ready and one terminating endpoint.
SERVICE = {
    "kind": "Service",
    "metadata": {"name": "svc", "namespace": "ns"},
    "spec": {
        "type": "NodePort",
        "clusterIP": "10.96.0.5",
        "selector": {"app": "web"},
        "ports": [{"name": "http", "protocol": "TCP", "port": 80, "targetPort": 8080, "nodePort": 30080}],
    },
}
SLICE = {
    "metadata": {"name": "svc-x", "namespace": "ns", "labels": {"kubernetes.io/service-name": "svc"}},
    "ports": [{"name": "http", "protocol": "TCP", "port": 8080}],
    "endpoints": [
        {"addresses": ["10.244.0.5"], "conditions": {"ready": True}, "nodeName": "w1",
         "targetRef": {"kind": "Pod", "name": "p"}},
        {"addresses": ["10.244.0.6"], "conditions": {"ready": False, "terminating": True}, "nodeName": "w1"},
    ],
}  # fmt: skip
DISCOVERY = {
    "kind": "APIResourceList",
    "groupVersion": "discovery.k8s.io/v1",
    "resources": [{"name": "endpointslices", "kind": "EndpointSlice", "namespaced": True, "verbs": ["get", "list"]}],
}

RESOURCES = {
    "kind": "APIResourceList",
    "groupVersion": "v1",
    "resources": [
        {"name": "nodes", "kind": "Node", "namespaced": False, "verbs": ["get", "list"]},
        {"name": "pods", "kind": "Pod", "namespaced": True, "verbs": ["get", "list"]},
        {"name": "events", "kind": "Event", "namespaced": True, "verbs": ["list"]},
        {"name": "configmaps", "kind": "ConfigMap", "namespaced": True, "verbs": ["get", "list"]},
        {"name": "services", "kind": "Service", "namespaced": True, "verbs": ["get", "list"]},
    ],
}
APPS = {
    "kind": "APIResourceList",
    "groupVersion": "apps/v1",
    "resources": [{"name": "deployments", "kind": "Deployment", "namespaced": True, "verbs": ["get", "list"]}],
}

# A ConfigMap with data and the last-applied annotation, at /api/v1/namespaces/ns/configmaps/cm.
CONFIG_MAP = {
    "apiVersion": "v1",
    "kind": "ConfigMap",
    "metadata": {
        "name": "cm",
        "namespace": "ns",
        "annotations": {"kubectl.kubernetes.io/last-applied-configuration": '{"data": {"password": "p"}}'},
    },
    "data": {"password": "p", "mode": "x"},
}

# A pod with an env value and managedFields, at /api/v1/namespaces/env/pods.
ENV_POD = {
    "apiVersion": "v1",
    "kind": "Pod",
    "metadata": {
        "name": "p",
        "namespace": "env",
        "uid": "u1",
        "managedFields": [{"manager": "kubelet", "operation": "Update"}],
        "ownerReferences": [{"kind": "ReplicaSet", "name": "p-1", "controller": True}],
    },
    "spec": {
        "nodeName": "w1",
        "nodeSelector": {"kubernetes.io/hostname": "w1"},
        "containers": [{"name": "c", "image": "app:1", "env": [{"name": "TOKEN", "value": "secret"}]}],
    },
    "status": {"phase": "Running", "podIPs": [{"ip": "10.244.0.5"}]},
}

# The Deployment ns/web, pinned to w1, at /apis/apps/v1/deployments.
DEPLOYMENT = {
    "kind": "Deployment",
    "metadata": {"name": "web", "namespace": "ns", "generation": 1},
    "spec": {"replicas": 2, "template": {"spec": {"nodeSelector": {"kubernetes.io/hostname": "w1"}}}},
    "status": {"observedGeneration": 1, "readyReplicas": 1, "updatedReplicas": 2, "availableReplicas": 1},
}

# The fake ssh: ssh [options] <host> -- <remote>. It appends the remote command to $FAKE_SSH_LOG as one
# JSON line.
FAKE_SSH = """\
import json, os, shlex, sys
remote = sys.argv[-1]
with open(os.environ["FAKE_SSH_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps(remote) + "\\n")
with open(os.environ["FAKE_SSH_LOG"] + ".argv", "a", encoding="utf-8") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
words = shlex.split(remote)
PREFIX = ["env", "-u", "LC_ALL", "LC_MESSAGES=C", "PATH=$PATH:/usr/local/sbin:/usr/sbin:/sbin"]
if words[: len(PREFIX)] == PREFIX:
    words = words[len(PREFIX) :]  # the start of each command of ktest-api
END = None  # the seconds of `timeout -k 2 <seconds>`: Limits.max_seconds or the timeout of node.file()
if words[:3] == ["timeout", "-k", "2"]:
    END, words = float(words[3]), words[4:]
if words[:3] == ["sudo", "-n", "--"]:
    words = words[3:]
if words[:1] == ["nsenter"]:
    words = words[words.index("--") + 1 :]  # nsenter --net=/proc/<pid>/ns/net -- <command>
GREP = (
    "/etc/os-release:NAME=Debian\\n/proc/meminfo:MemTotal: 2048 kB\\n"
    "/proc/stat:btime 1000\\n/proc/uptime:10.0 20.0\\n"
)
SANDBOX = {"id": "sb1", "metadata": {"name": "p", "namespace": "env", "uid": "u1"}, "state": "SANDBOX_READY"}
APT = (
    "Start-Date: 2026-12-01  10:00:00\\nCommandline: apt-get install jq\\nRequested-By: ansible (1000)\\n"
    "Install: jq:amd64 (1.7.1-6), libjq1:amd64 (1.7.1-6, automatic)\\nEnd-Date: 2026-12-01  10:00:02\\n\\n"
    "Start-Date: 2026-12-20  21:49:58\\nUpgrade: curl:amd64 (8.14.1-2, 8.14.1-3)\\nEnd-Date: 2026-12-20  21:49:59\\n"
)
NFT = [
    {"metainfo": {"version": "1.1.3"}},
    {"table": {"family": "ip", "name": "filter", "handle": 1}},
    {"chain": {"family": "ip", "table": "filter", "name": "INPUT", "handle": 1, "type": "filter", "hook": "input",
               "prio": 0, "policy": "accept"}},
    {"chain": {"family": "ip", "table": "filter", "name": "KUBE-FIREWALL", "handle": 2}},
    {"rule": {"family": "ip", "table": "filter", "chain": "INPUT", "handle": 3,
              "expr": [{"counter": {"packets": 7, "bytes": 420}}, {"jump": {"target": "KUBE-FIREWALL"}}]}},
]
DIG = (
    "- type: MESSAGE\\n  message:\\n    type: RECURSIVE_RESPONSE\\n"
    "    query_time: !!timestamp 2026-12-21T04:32:25.459Z\\n    response_time: !!timestamp 2026-12-21T04:32:25.460Z\\n"
    "    response_address: \\"%s\\"\\n    response_message_data:\\n      status: %s\\n"
    "      QUESTION_SECTION:\\n        - '%s. IN %s'\\n%s"
)
DIG_A = "      ANSWER_SECTION:\\n        - '%s. 30 IN A 10.96.0.1'\\n"
PING = "3 packets transmitted, 3 received, 0% packet loss\\nrtt min/avg/max/mdev = 0.1/0.2/0.3/0.1 ms\\n"
PROC = {
    "/proc/sys/net/netfilter/nf_conntrack_count": "5",
    "/proc/sys/net/netfilter/nf_conntrack_max": "100",
    "/proc/net/stat/nf_conntrack": "entries drop early_drop\\n00000005 00000001 00000000\\n00000005 00000002 00000000",
    "/proc/sys/net/ipv4/ip_forward": "1",
}
CAT = {
    "/proc/meminfo": "MemTotal:  2048 kB\\n",
    "/proc/loadavg": "0.1 0.2 0.3 1/2 3\\n",
    "/etc/kubernetes/admin.conf": (
        "apiVersion: v1\\nkind: Config\\nclusters:\\n- name: k\\n  cluster:\\n    server: https://10.0.0.1:6443\\n"
        "users:\\n- name: admin\\n  user:\\n    client-certificate-data: Q0VSVA==\\n    client-key-data: S0VZ\\n"
        "- name: bot\\n  user:\\n    token: abc\\n"
    ),
    "/etc/kubernetes/bad.conf": "users: [\\n",
    "/etc/kubernetes/pki/ca.key": "-----BEGIN PRIVATE KEY-----\\nS0VZ\\n-----END PRIVATE KEY-----\\n",
}
LINKS = {
    "/sys/class/net/eth0/device/config": "/sys/devices/pci0000:00/0000:00:1f.6/config",
    "/sys/class/net/eth0/mtu": "/sys/devices/pci0000:00/0000:00:1f.6/net/eth0/mtu",
    "/etc/resolv.conf": "/run/systemd/resolve/stub-resolv.conf",
    "/var/lib/kubelet/pki/kubelet-client-current.pem": "/var/lib/kubelet/pki/kubelet-client-2026-01-01-00-00-00.pem",
}
if words[:3] == ["realpath", "-e", "--"]:
    path = words[3]
    if path == "/var/log/missing":
        print(f"realpath: {path}: No such file or directory", file=sys.stderr)
        sys.exit(1)
    print(LINKS.get(path, path))
elif words[:2] == ["head", "-c"] and words[-1] in CAT:
    print(CAT[words[-1]], end="")
elif words[:2] == ["openssl", "x509"]:
    print(f"Could not open file or uri for loading certificate from {words[-1]}: No such file", file=sys.stderr)
    sys.exit(1)
elif words == ["ip", "-j", "-d", "addr", "show"]:
    print(json.dumps([{"ifname": "eth0", "mtu": 1500, "flags": ["UP"], "operstate": "UP",
                       "addr_info": [{"family": "inet", "local": "10.0.0.1", "prefixlen": 24}]}]))
elif words[:5] == ["ip", "-j", "link", "show", "dev"] and words[5] != "eth0":
    print(f'Device "{words[5]}" does not exist.', file=sys.stderr)
    sys.exit(1)
elif words == ["nft", "-j", "list", "ruleset"]:
    print(json.dumps({"nftables": NFT}))
elif words[:5] == ["ip", "-j", "-s", "-s", "link"]:
    print(json.dumps([{"ifname": words[-1], "stats64": {"rx": {"bytes": 10, "dropped": 2}, "tx": {"bytes": 20}}}]))
elif words[:2] == ["ethtool", "-S"]:
    print("NIC statistics:\\n     rx_missed: 3\\n     tx_timeout: 0")
elif words == ["uname", "-n", "-r", "-m"]:
    print("w1 6.1.0 x86_64")
elif words[:4] == ["grep", "-H", "^", "--"]:
    missing = [f for f in words[4:] if f not in PROC]
    print("".join(f"{f}:{line}\\n" for f in words[4:] if f in PROC for line in PROC[f].splitlines()), end="")
    for f in missing:
        print(f"grep: {f}: No such file or directory", file=sys.stderr)
    sys.exit(2 if missing else 0)
elif words[:2] == ["grep", "-H"]:
    print(GREP, end="")
elif words == ["cat", "/proc/cmdline"]:
    print("BOOT_IMAGE=/vmlinuz root=UUID=abc ro console=tty0 console=ttyS0,115200 quiet")
elif words[:2] == ["find", "/var/log/apt"]:
    print("/var/log/apt/history.log\\n/var/log/apt/history.log.1.gz")
elif words[:3] == ["zcat", "-f", "--"]:
    print(APT, end="")
elif words == ["cat", "/proc/modules"]:
    print("overlay 151552 0 - Live 0x0\\nnf_conntrack 172032 1 nf_nat, Live 0x0\\nnf_nat 49152 0 - Live 0x0")
elif words == ["crictl", "images", "-o", "json"]:
    print(json.dumps({"images": [{"id": "sha256:aa", "repoTags": ["registry.k8s.io/pause:3.9"], "repoDigests": [],
                                  "size": "1000"}]}))
elif words[:3] == ["systemctl", "show", "-p"] and words[-2] == "--" and words[-1] != "--":
    name = words[-1] if "." in words[-1] else words[-1] + ".service"
    if name == "nosuch.service":
        print("Id=nosuch.service\\nLoadState=not-found\\nActiveState=inactive")
    else:
        print(f"Id={name}\\nLoadState=loaded\\nActiveState=active\\nSubState=running\\nMainPID=42\\nNRestarts=1")
elif words == ["lscpu", "-J"]:
    print(json.dumps({"lscpu": [{"field": "CPU(s):", "data": "2"}, {"field": "Model name:", "data": "fake"}]}))
elif words == ["timedatectl", "show"]:
    print("NTPSynchronized=yes")
elif words == ["timeout", "-k", "1", "5", "timedatectl", "timesync-status"]:
    print("Failed to query server: The name org.freedesktop.timesync1 was not provided", file=sys.stderr)
    sys.exit(1)
elif words == ["ps", "-eo", "pid=,ppid=,etimes=,stat=,comm:15=,args="]:
    print("  900   800     0 R+   ps              ps -eo pid=,ppid=,etimes=,stat=,comm:15=,args=")  # ps lists itself
elif words[:2] == ["dpkg-query", "-W"]:
    print("bash\t5.2.37-2\tamd64\tii ")  # a real node has packages
elif words[:3] == ["env", "LC_CTYPE=C.UTF-8", "df"]:
    print("Type 1B-blocks Used Avail Inodes IUsed Mounted on Filesystem")  # df always gives its header
    print("ext4 1000 400 600 100 10 / /dev/sda1")
elif words[:2] == ["systemctl", "list-units"]:
    print("kubelet.service loaded active running kubelet")  # a real node has units
elif words == ["crictl", "ps", "-a", "-o", "json"]:
    print(json.dumps({"containers": []}))  # crictl prints the empty list, never an empty output
elif words == ["crictl", "pods", "-o", "json"]:
    print(json.dumps({"items": [SANDBOX]}))
elif words == ["crictl", "inspectp", "-o", "json", "sb1"]:
    print(json.dumps({"status": {"id": "sb1", "state": "SANDBOX_READY"},
                      "info": {"pid": 42, "config": {"dns_config": {"servers": ["10.96.0.10"]}}}}))
elif words[:1] == ["dig"] and words[-2] == "@10.96.0.99":
    print("- type: DIG_ERROR\\n  message: |\\n    no servers could be reached")
    sys.exit(9)
elif words[:1] == ["dig"]:
    status, answer = ("NXDOMAIN", "") if words[-1].startswith("nothere.") else ("NOERROR", DIG_A % words[-1])
    print(DIG % (words[-2][1:], status, words[-1], words[-3], answer), end="")
elif words[:4] == ["ip", "-j", "route", "get"]:
    print(json.dumps([{"dst": words[4], "dev": "eth0", "prefsrc": "10.244.0.5"}]))
elif words[:1] == ["ping"]:
    print(PING, end="")
elif words == ["date", "+%s.%N"]:
    print("1000.0")
elif words == ["cat", "/proc/uptime"]:
    print("10.0 20.0")
elif words[:2] == ["head", "-c"]:
    path = words[-1]
    if path == "/var/log/big":
        print("x" * 70000, end="")
    elif path == "/var/log/root-only":
        print(f"head: cannot open '{path}' for reading: Permission denied", file=sys.stderr)
        sys.exit(1)
    elif path == "/var/log/missing":
        print(f"head: cannot open '{path}' for reading: No such file or directory", file=sys.stderr)
        sys.exit(1)
    elif path == "/var/log/fifo":
        import time
        time.sleep(END or 0)
        sys.exit(124)  # timeout ends the read of a FIFO
    else:
        print(f"the text of {path}", end="")
"""


class _API(http.server.BaseHTTPRequestHandler):
    """A cluster with the node w1, the ConfigMap ns/cm and the pod env/p (also by its name), and no other objects. It
    records the method and the path of each call."""

    def do_GET(self) -> None:
        self.record()
        path = self.path.split("?")[0]
        if path == "/api/v1":
            body: dict[str, Any] = RESOURCES
        elif path == "/apis/apps/v1":
            body = APPS
        elif path == "/api/v1/namespaces/ns/configmaps/cm":
            body = CONFIG_MAP
        elif path == "/apis/discovery.k8s.io/v1":
            body = DISCOVERY
        elif path == "/api/v1/nodes/w1/proxy/stats/summary":
            body = STATS
        elif path == "/api/v1/nodes/w1/proxy/configz":
            body = CONFIGZ
        elif path in ("/readyz", "/livez"):
            self.reply_text(200, f"[+]ping ok\n[+]etcd ok\n{path[1:]} check passed\n")
            return
        elif path == "/api/v1/namespaces/ns/services/svc":
            body = SERVICE
        elif path == "/apis/discovery.k8s.io/v1/namespaces/ns/endpointslices":
            body = {"kind": "EndpointSliceList", "items": [SLICE]}
        elif path.startswith("/api/v1/nodes/") or path.startswith("/api/v1/namespaces/ns/services/"):
            self.reply(404, {"kind": "Status", "reason": "NotFound", "message": "not found", "code": 404})
            return
        elif path == "/apis/apps/v1/deployments":
            body = {"kind": "DeploymentList", "items": [DEPLOYMENT]}
        elif path == "/api/v1/nodes":
            body = {"kind": "NodeList", "items": [NODE]}
        elif path == "/api/v1/namespaces/env/pods":
            body = {"kind": "PodList", "items": [ENV_POD]}
        elif path == "/api/v1/namespaces/env/pods/p":
            body = ENV_POD
        elif path.startswith("/api/v1/namespaces/env/pods/"):
            self.reply(404, {"kind": "Status", "reason": "NotFound", "message": "pods not found", "code": 404})
            return
        else:
            body = {"items": []}
        self.reply(200, body)

    def do_other(self) -> None:
        self.record()
        self.reply(405, {"kind": "Status", "message": "the fake API only reads", "code": 405})

    do_POST = do_PUT = do_PATCH = do_DELETE = do_other

    def record(self) -> None:
        assert isinstance(self.server, _Server)
        self.server.calls.append((self.command, self.path))

    def reply(self, code: int, body: dict[str, Any]) -> None:
        self.reply_text(code, json.dumps(body), "application/json")

    def reply_text(self, code: int, text: str, content_type: str = "text/plain") -> None:
        data = text.encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    @override
    def log_message(self, format: str, *args: object) -> None:
        pass


class _Server(http.server.ThreadingHTTPServer):
    calls: list[tuple[str, str]]


def split_remote(remote: str) -> list[str]:
    """The words of a remote command, as the shell of the node splits them, without the start of each
    command of ktest-api: PATH_PREFIX (the PATH and the language of the messages), and `timeout -k 2
    <seconds>` (Limits.max_seconds). The test test_each_node_command_ends_on_the_node checks the timeout."""
    words = shlex.split(remote)
    prefix = shlex.split(PATH_PREFIX)
    words = words[len(prefix) :] if words[: len(prefix)] == prefix else words
    return words[4:] if words[:3] == ["timeout", "-k", "2"] else words


def command_of(remote: str) -> str | list[str]:
    """The command that ktest-api gave: a str for `sh -c <cmd>`, else the exact command (a list). Without
    the PATH and the sudo prefix."""
    words = split_remote(remote)
    if words[:3] == ["sudo", "-n", "--"]:
        words = words[3:]
    elif words[:2] == ["sudo", "-n"]:
        words = words[2:]
    if words[:2] == ["sh", "-c"] and len(words) == 3:
        return words[2]
    return words


class SiteTestCase(unittest.TestCase):
    """self.t is a Platform of the fake site, with the node w1 and the limits of the profile read.
    self.commands() gives the commands that reached ssh. self.api_calls() gives the method and the path
    of each call to the API server."""

    @override
    def setUp(self) -> None:
        root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        self.api = _Server(("127.0.0.1", 0), _API)
        self.api.calls = []
        threading.Thread(target=self.api.serve_forever, daemon=True).start()
        self.addCleanup(self.api.server_close)
        self.addCleanup(self.api.shutdown)
        (root / "bin").mkdir()
        ssh = root / "bin" / "ssh"
        ssh.write_text(f"#!{sys.executable}\n{FAKE_SSH}", encoding="utf-8")
        ssh.chmod(0o755)
        self.log = root / "ssh.log"
        self.log.touch()
        self.inventory = str(root / "inventory.yaml")
        self.kubeconfig = str(root / "kubeconfig")
        (root / "inventory.yaml").write_text("all: {hosts: {w1: {ansible_host: 10.0.0.1, ansible_user: u}}}\n")
        port = self.api.server_address[1]
        (root / "kubeconfig").write_text(
            json.dumps(
                {
                    "apiVersion": "v1",
                    "kind": "Config",
                    "current-context": "fake",
                    "clusters": [{"name": "fake", "cluster": {"server": f"http://127.0.0.1:{port}"}}],
                    "users": [{"name": "fake", "user": {"token": "x"}}],
                    "contexts": [{"name": "fake", "context": {"cluster": "fake", "user": "fake"}}],
                }
            )
        )
        env = {"PATH": f"{root / 'bin'}:{os.environ.get('PATH', '')}", "FAKE_SSH_LOG": str(self.log)}
        self.enterContext(mock.patch.dict(os.environ, env))
        self.t = self.enterContext(
            ktest_api.Platform(
                inventory=str(root / "inventory.yaml"),
                kubeconfig=str(root / "kubeconfig"),
                limits=PROFILES["read"].limits,
            )
        )
        self.api.calls.clear()  # the start of the Platform reads the nodes: this is not a call of a test

    def commands(self) -> list[str | list[str]]:
        return [command_of(json.loads(line)) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def raw_remotes(self) -> list[str]:
        """The remote commands that reached ssh, as ssh sent them."""
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def remote_argv(self) -> list[list[str]]:
        """The remote commands that reached ssh, each split as the shell of the node splits it: with the
        sudo prefix, and `sh -c <cmd>` for a shell command. Without the PATH of ktest-api."""
        return [split_remote(json.loads(line)) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def ssh_argv(self) -> list[list[str]]:
        """The arguments of each ssh call, without the program name."""
        path = self.log.with_name(self.log.name + ".argv")
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def api_calls(self) -> list[tuple[str, str]]:
        return list(self.api.calls)
