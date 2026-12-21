# ktest-mcp

ktest-mcp is an MCP server.
It gives an agent tools for a Kubernetes site:

- the nodes, over SSH,
- the cluster, through its API,
- the builds of a Concourse job and the log of a build.

The server only reads.
It has no tool that changes the site.
The profile `diagnose` also sends test packets between two pods, and DNS queries from a pod.
A probe changes no state.

ktest-mcp uses [ktest-api](https://github.com/asdf57/ktest-api), as [ktest](https://github.com/asdf57/ktest) does.
It uses only the public API of ktest-api.

ktest-mcp needs:

- Python 3.12,
- an Ansible inventory of the nodes,
- SSH access to the nodes,
- a kubeconfig of the cluster.

## Install

```sh
uv tool install git+ssh://git@github.com/asdf57/ktest-mcp.git
```

## Start the server

```sh
ktest-mcp --inventory hosts.yaml --kubeconfig kubeconfig
```

The server uses stdio by default.
The client of the agent starts the server and talks to it through a pipe.

Over stdio the server answers two kinds of bad frame with one JSON-RPC error (code -32600), and runs no
tool for them:

- a JSON-RPC batch array (also the empty array). MCP removed batches in the 2025-06-18 spec.
- a request with an id that the session already used. The server runs the first request with that id only.

The streamable HTTP transport of the MCP SDK already answers a batch with the same error.

`python -m ktest_mcp` is the same as `ktest-mcp`.

### Options

The site:

- `--inventory FILE`: the Ansible inventory of the nodes. This option is necessary.
- `--kubeconfig FILE`: the kubeconfig of the cluster. This option is necessary.
- `--context NAME`: the context of the kubeconfig. The default is the `current-context` of the kubeconfig.

The server does not read `$KTEST_INVENTORY` or `$KTEST_KUBECONFIG`.
Give the two options.

SSH:

- `--user NAME`: the SSH user. The default user comes from the inventory.
- `--ssh-key FILE`: the private key of the SSH user. The default is `$KTEST_SSH_KEY`. Without it, SSH uses the SSH agent.
- `--known-hosts FILE`: SSH checks the host key of each node against this known_hosts file.
  SSH refuses a node that is not in the file, or that has a different key.
  Without this option, SSH does not check the host keys.

Concourse (only for the tools `ci_builds` and `ci_build_log`):

- `--concourse-url URL`: the Concourse. The server reads the password from `$CONCOURSE_PASSWORD`.
- `--concourse-user NAME`: a local Concourse user that can only read. The default is `ktest`.
- `--concourse-team NAME`: the team. The default is `main`.

The profile:

- `--profile NAME`: the profile: `read` (the default) or `diagnose`. See [Profiles](#profiles).

HTTP:

- `--http HOST:PORT`: serve MCP over HTTP at `http://HOST:PORT/mcp`, not over stdio.
  This is the streamable HTTP transport of MCP.
  `--http 8080` uses the host `127.0.0.1`.
- `--token-file FILE`: the file with the bearer token. See [HTTP mode](#http-mode).
- `--allowed-host NAME`: a host name or address that the clients use for the server. See [HTTP mode](#http-mode).

### HTTP mode

Only the HTTP mode needs a token.
In stdio mode, the client starts the server, and no other process can talk to it.

The token:

- With `--token-file`, each request must send the token as `Authorization: Bearer <token>`.
- A request without the correct token gets 401. No tool runs.
- Only the owner of the token file may have access to it (for example mode 600). Else the server does not start.
- A host that is not loopback (for example `0.0.0.0`) needs a token file. Else the server does not start.

The Host and Origin checks:

- The server refuses a request with a `Host` header for an unknown host (421).
- The server refuses a request with an `Origin` header for an unknown host (403).
- Thus a web page in a browser cannot call the server (DNS rebinding).
- The bind host and the localhost forms are always known.
- `--allowed-host NAME` adds a known name or address. Give it without a port.
- Give `--allowed-host` one time for each name.

### The audit line

The server writes one log line to stderr for each call of a tool.
The line has:

- the tool name, as a JSON string cut to 60 characters (a newline in a name cannot start a second line),
- the arguments as JSON, each value cut to 60 characters,
- the count and the names of the unknown arguments, as JSON, cut to 60 characters (never their values),
- the profile,
- `ok` or `error`,
- the size of the reply.

A page also has `page=I/N`, the first 6 characters of its cursor, and the tool that gave the answer.
For example: `... ok size=19873 page=7/7 cursor=Xc81Qe origin=node_journal`.
The log line shows only the first 6 characters of the `cursor` argument of `result_page`.

The server refuses an argument that the tool does not have, before the call.
Thus a long value cannot push the other arguments out of the line.

At start, the server writes the profile and the count of its tools to stderr.
For example: `profile read: 48 tools (47 read, 1 page)` (without a Concourse),
or `profile diagnose: 53 tools (49 read, 3 probe, 1 page)`.

## Profiles

A profile holds each setting that decides what an agent may touch, and how much.

- The server selects one profile at start (`--profile`).
- The profile stays the same while the server runs.
- To add or change a profile, edit `src/ktest_mcp/profiles.py`.
- Each entry of `PROFILES` gives each setting, each field of `Limits` and each field of `Bounds`.
  The classes `Profile` and `Bounds` have no defaults.

A profile has these settings:

- `tools`: the tool classes. ktest-mcp decides which methods of ktest-api an agent can reach.
- `limits`: a `ktest_api.Limits`. ktest-mcp holds the values. ktest-api enforces them.
  A refused call raises `ktest_api.Refused`, and nothing goes to the node or to the API.
- `bounds`: a `Bounds`: the most data of one answer of a tool (see [The bounds](#the-bounds)). ktest-mcp holds and applies them.
- `rate_limit`: the most calls of each tool in each minute (a sliding window of 60 seconds). `None` is no limit.

### The profiles `read` and `diagnose`

There are two profiles:

- `read`: the read tools. They change nothing.
- `diagnose`: the read tools and the probe tools. A probe sends test packets between two pods, or one DNS query
  from a pod. It changes no state.

The two profiles have the same limits and the same bounds.

| Setting | `read` | `diagnose` |
|---------|--------|------------|
| `tools` | the read tools (`ReadTools`) | the read tools and the probe tools (`ReadTools`, `ProbeTools`) |
| `limits.read_only` | `True` | `True` |
| `limits.kinds` | the kinds of `k8s_get` and `k8s_list` (no Secret) | the same |
| `limits.allowed_file_paths` | see the list below | the same |
| `limits.allowed_certificate_paths` | the certificates of kubeadm and of the kubelet (see below) | the same |
| `limits.max_seconds` | 30 | 30 |
| `bounds.list_items` | 5000 | 5000 |
| `bounds.file_bytes` | 65536 | 65536 |
| `bounds.journal_entries` | 1000 | 1000 |
| `bounds.log_lines` | 200 | 200 |
| `bounds.log_bytes` | 1 MiB | 1 MiB |
| `bounds.log_scan_bytes` | 16 MiB (16777216) | 16 MiB (16777216) |
| `bounds.log_context` | 5 | 5 |
| `bounds.ci_log_bytes` | 200 MB (200000000) | 200 MB (200000000) |
| `bounds.text_arg_chars` | 200 | 200 |
| `bounds.sysctl_names` | 50 | 50 |
| `bounds.page_bytes` | 20000 | 20000 |
| `bounds.object_bytes` | 60000 | 60000 |
| `bounds.cache_bytes` | 32 MiB (33554432) | 32 MiB (33554432) |
| `rate_limit` | 60 | 60 |

With `read_only`, each write action of ktest-api raises `Refused` before anything goes out.
The Kubernetes client also refuses each request that is not a GET.
It also refuses a GET of `exec`, `attach`, `portforward` and `proxy`.
It allows two proxy requests of the kubelet of a node:

- the stats summary (`k8s_top_nodes`, `k8s_top_pods`);
- the configz (`k8s_kubelet_config`).

### The allowed file paths

`node_file` reads only a path that matches one of these patterns.
`node_sysctls` reads only a sysctl whose file under `/proc/sys` matches.
The patterns are fnmatch patterns: `*` also matches `/`.
`[!x]` matches one character that is not `x`.

```
/etc/os-release
/usr/lib/os-release
/etc/hostname
/etc/hosts
/etc/resolv.conf
/run/systemd/resolve/resolv.conf
/run/systemd/resolve/stub-resolv.conf
/etc/cni/net.d/*.conflist
/etc/cni/net.d/*.conf
/etc/containerd/config.toml
/etc/systemd/system/*.service
/var/log/*
/proc/meminfo
/proc/loadavg
/proc/cpuinfo
/proc/pressure/*
/proc/sys/net/[!i]*
/proc/sys/net/ipv6/*
/proc/sys/net/ipv4/[!t]*
/proc/sys/net/ipv4/tcp_[!f]*
/proc/sys/net/ipv4/tcp_f[!a]*
/proc/sys/net/ipv4/tcp_fastopen
/proc/sys/net/ipv4/tcp_fastopen_blackhole_timeout_sec
/proc/sys/kernel/*
/proc/sys/vm/*
/proc/sys/fs/[!b]*
/sys/class/net/*
/sys/devices/virtual/net/*
/sys/devices/pci*/net/*
/sys/devices/system/cpu/online
/sys/fs/cgroup/*
```

Some entries are the real paths of other entries:

- `/usr/lib/os-release` is the real path of `/etc/os-release` on Debian.
- `/run/systemd/resolve/*` holds the real path of `/etc/resolv.conf` with systemd-resolved.
- `/sys/devices/virtual/net/*` holds the real path of a virtual interface (veth, bridge, vxlan).
- `/sys/devices/pci*/net/*` holds the real path of a physical interface.
  The PCI files of the device (`config`, `rom`) are not under `net/`.

The sysctl patterns leave out two files:

- `net/ipv4/tcp_fastopen_key` holds a key. An SSH user root can read it.
- `fs/binfmt_misc` is an automount. A read mounts it.
  In `/proc/sys/fs`, only `binfmt_misc` starts with `b`.

### The certificate paths

`limits.allowed_certificate_paths` holds these paths.
ktest-api enforces them in `node.certificate()`.

`node_certificates` reads each exact path of the list, with sudo.
It leaves out a path that does not exist on the node.
It does not read a pattern (with `*`, `?` or `[`).
A pattern only allows a real path.

```
/etc/kubernetes/pki/ca.crt
/etc/kubernetes/pki/apiserver.crt
/etc/kubernetes/pki/apiserver-etcd-client.crt
/etc/kubernetes/pki/apiserver-kubelet-client.crt
/etc/kubernetes/pki/front-proxy-ca.crt
/etc/kubernetes/pki/front-proxy-client.crt
/etc/kubernetes/pki/etcd/ca.crt
/etc/kubernetes/pki/etcd/server.crt
/etc/kubernetes/pki/etcd/peer.crt
/etc/kubernetes/pki/etcd/healthcheck-client.crt
/var/lib/kubelet/pki/kubelet-client-current.pem
/var/lib/kubelet/pki/kubelet-client-*.pem
/var/lib/kubelet/pki/kubelet.crt
```

`kubelet-client-*.pem` allows the real path of `kubelet-client-current.pem` (a symlink).

The certificate paths are separate from the file paths:

- `node_certificates` gives only the subject, the issuer and the dates (`openssl x509 -noout`).
- `node_file` gives the content of a file.
- `kubelet-client-current.pem` also holds the private key of the kubelet.
- Thus no pattern of `allowed_file_paths` matches it, and `node_file` refuses it.

### The limits

`Limits` of ktest-api has one limit of time:

- `max_seconds`: the longest time of each node command and each Kubernetes request.

`Limits` has no size limit. The sizes are in `Bounds`.

### The bounds

`Bounds` holds the most data of one answer.
ktest-mcp applies a bound with one function: `bound(argument, ceiling)`.

- A call without the size argument gets the bound.
- A call with a larger value gets the bound.
- A call with a smaller value gets that value.
- A value smaller than 1 is an error.

The tools give the bound to ktest-api as a size parameter, so less data comes from the source:

- `limit`: the first N items of a list.
- `tail`: the newest N lines or entries.
- `max_bytes`: at most N bytes.

| Tool | Size argument | Bound (`Bounds`) | Filters |
|------|---------------|------------------|---------|
| `node_journal` | `tail` | `journal_entries` | `units`, `match`, `boot`, `since`, `until`, `priority`, `kernel` |
| `node_kernel_problems` | `tail` | `journal_entries` | `boot` |
| `node_file` | - | `file_bytes` | `path` |
| `node_resources` | - | `file_bytes` (each file) | - |
| `node_container_logs` | `tail` | `log_lines`, `log_bytes`; `log_scan_bytes` and `log_context` for a search | `container`, `since`, `until`, `match`, `context` |
| `node_containers` | - | - | `state`, `pod`, `name` |
| `node_sandboxes` | - | - | `namespace`, `state` |
| `node_images` | - | - | `name` |
| `node_modules` | - | - | `name` |
| `node_sysctls` | - | `sysctl_names` (the count of names) | `names` |
| `k8s_list` | `limit` | `list_items` | `kind`, `namespace`, `all_namespaces`, `label_selector`, `field_selector` |
| `k8s_events` | `limit` | `list_items` | `namespace`, `object_name`, `warnings_only` |
| `k8s_nodes` | `limit` | `list_items` | - |
| `k8s_pods` | `limit` | `list_items` | `namespace`, `label_selector`, `node` |
| `k8s_workloads` | `limit` | `list_items` | `kind`, `namespace` |
| `k8s_top_nodes` | - | `list_items` (the nodes) | - |
| `k8s_top_pods` | `limit` (after the sort) | `list_items` (the nodes, and the pods) | `node`, `namespace` |
| `k8s_logs` | `tail` | `log_lines`, `log_bytes`; `log_scan_bytes` and `log_context` for a search | `container`, `previous`, `since`, `until`, `match`, `context` |
| `ci_build_log` | `tail` | `log_lines`, and `ci_log_bytes` for the bytes that it reads | `attempt`, `start`, `match` |
| `ci_builds` | `limit` | `list_items` | - |
| `node_link_stats` | - | - | `match` |
| `node_nftables_chains` | - | - | `family` |

Other arguments select a part of the answer:

- `interface` (`node_neighbors`, `node_fdb`, `node_link`): only the entries of that interface.
- `pattern` (`node_packages`) and `name` (`node_processes`): only the matching rows.
- `package` and `since` (`node_apt_history`): only the events that change the package, or that start at that
  local time of the node or later.
- `sort` (`k8s_top_pods`): `"cpu"` (the default) or `"memory"`. Another value is an error.
- `start` (`ci_build_log`): `tail` lines from the line `start`, not the last lines.

### A search in a log

`k8s_logs` and `node_container_logs` have the same search arguments.
Each line of the answer starts with its time (RFC 3339, UTC, to the microsecond).

- `since` and `until`: RFC 3339 times with a zone, for example `2026-12-20T10:00:00Z`.
  The tool compares the times to the microsecond. A time without a zone is an error.
- `match`: only the lines that contain this text (plain text, case-sensitive).
- `context`: with `match`, also this many lines before and after each match (0 to `log_context`).
  Without `match`, `context` is an error.
  Groups that overlap or touch become one group. A line `--` separates two groups.
- Without `until` and `match`, the source gets `tail`, `since` and `log_bytes`, as before.
- With `until` or `match`, the tool scans:
  - The source sends at most `log_scan_bytes` from `since` on. It gets no `tail`.
  - The tool filters `since` and `until`. `until` is a filter: it never stops the read.
  - The tool keeps the newest `tail` lines (with `match`: the newest `tail` matches).
  - The tool cuts the text to `log_bytes` and keeps its start, as `ci_build_log` does.
- `truncated` is `true` if `log_scan_bytes` or `log_bytes` cut the log.

The other tools give small answers. They have no size argument.

`text_arg_chars` bounds each free-text argument: `match` of `node_journal`, `k8s_logs`, `node_container_logs` and
`ci_build_log` and `node_link_stats`, and `name` of `node_processes`, `node_images` and `node_modules`.
A longer value is an error.
A free-text argument with a NUL character is also an error.

`units` of `node_journal` takes exact unit names. A glob (`*`, `?`, `[`) is an error.

### The rate limit

Each tool takes at most `rate_limit` calls in each minute (a sliding window of 60 seconds).

- The profiles `read` and `diagnose` have 60: one call each second on average, for one agent.
- Each tool has its own count. `result_page` is a tool, so it also has its own count.
- There is no command line option for it.
  To change it, give `rate_limit` a number (or `None`: no limit) in `profiles.py`.

A call over the rate limit gets the error "rate limit: N calls per minute".

## Add the server to an agent

The client of the agent starts the server as a command, and talks to it over stdio.
Use the same command and options in each client.

If the client does not find `ktest-mcp`, give its full path (for example `~/.local/bin/ktest-mcp`).

### Claude Code

```sh
claude mcp add ktest -- ktest-mcp --inventory /path/to/hosts.yaml --kubeconfig /path/to/kubeconfig
```

### opencode

In `opencode.json`:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "ktest": {
      "type": "local",
      "command": ["ktest-mcp", "--inventory", "/path/to/hosts.yaml", "--kubeconfig", "/path/to/kubeconfig"]
    }
  }
}
```

### Codex

In `~/.codex/config.toml`:

```toml
[mcp_servers.ktest]
command = "ktest-mcp"
args = ["--inventory", "/path/to/hosts.yaml", "--kubeconfig", "/path/to/kubeconfig"]
```

### Cursor and Claude Desktop

In the MCP settings file (Cursor: `~/.cursor/mcp.json`; Claude Desktop: `claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "ktest": {
      "command": "ktest-mcp",
      "args": ["--inventory", "/path/to/hosts.yaml", "--kubeconfig", "/path/to/kubeconfig"]
    }
  }
}
```

### From a checkout

To start the server from a checkout of ktest-mcp without an install, use this command in place of `ktest-mcp`:

```sh
uv run --directory /path/to/ktest-mcp ktest-mcp --inventory /path/to/hosts.yaml --kubeconfig /path/to/kubeconfig
```

### Ask questions

Then ask questions in plain words. Examples:

- "List the nodes. Which pods in kube-system are not ready, and why?"
- "The kubelet on beelink restarted. Find the cause in its journal for the last hour."
- "Compare the kube* packages on all nodes. Which node has a different version?"
- "Which systemd units on zima failed or restarted in this boot?"
- "Is IP forwarding on (/proc/sys/net/ipv4/ip_forward) on each node?"
- "Read /etc/shadow on beelink." The agent must tell you that it cannot.
- "The pod kube-multus restarts often. Show its restarts, its node, and the errors in the journal
  of that node."
- "How many iptables rules does beelink have in the nat table? Which chains are the largest?"
- "Is there a hung task or an Oops in the kernel log of zima, also in the boot before?"
- "Which service started first on beelink: containerd or kubelet?"
- "When do the Kubernetes certificates on zima expire?"
- "Is a node short of memory or disk? Show the pressure and the fullest filesystems."
- "Why does the pod X not start? Look at its events."
- "How many processes run on zima, and are any in the state D or Z?"
- "The CI job deploy-web failed. Read its build log and find the cause in the cluster."
- "Read the Secret of the ServiceAccount default." The agent must tell you that it cannot.
- "Which process listens on port 10250 on beelink?"
- "Does flannel.1 on beelink have an FDB entry for each other node? Compare it with the neighbor table."
- "Which NICs, drivers and firmware do the nodes have? Is NTP in sync on each node?"
- With the profile `diagnose`: "Can the pod a reach the pod b? Which interface does the traffic leave and enter?
  Is the path MTU 1450? Does DNS work from the pod a?"

## Run the server in a container

The `Dockerfile` makes an image that serves MCP over HTTP on port 8080.

- One container serves one profile.
- For two profiles, run two containers with different ports and different tokens.
- The container runs as a user that is not root.

### Build the image

Give your user ID, so that the container user can read the files that you mount:

```sh
docker build --build-arg UID="$(id -u)" -t ktest-mcp .
```

### Make the token file

Make a token file that only you can read:

```sh
head -c 32 /dev/urandom | base64 > token
chmod 600 token
```

### Make the known_hosts file

The image starts the server with `--known-hosts`.
Thus SSH refuses a node that is not in the known_hosts file.

Copy the lines of the nodes from a known_hosts file that you trust:

```sh
for node in node1 node2; do ssh-keygen -F "$node" -f ~/.ssh/known_hosts | grep -v '^#'; done > known_hosts
```

Or get the keys with `ssh-keyscan node1 node2 > known_hosts`.
Then compare each fingerprint (`ssh-keygen -lf known_hosts`) with the fingerprint on the node.
On the node, use `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`.

For a node on a port other than 22, the line starts with `[address]:port`.

### Run the container

Mount these files read-only, at the paths of the command of the image:

- the inventory,
- the SSH key,
- the known_hosts file,
- the kubeconfig,
- the token file.

```sh
docker run -d --name ktest-mcp -p 127.0.0.1:8080:8080 -e PROFILE=read \
  -v "$PWD/hosts.yaml:/etc/ktest-mcp/inventory.yaml:ro" \
  -v "$PWD/ssh_key:/etc/ktest-mcp/ssh_key:ro" \
  -v "$PWD/known_hosts:/etc/ktest-mcp/known_hosts:ro" \
  -v "$PWD/kubeconfig:/etc/ktest-mcp/kubeconfig:ro" \
  -v "$PWD/token:/run/secrets/ktest-mcp-token:ro" \
  ktest-mcp
```

The image runs this command:

```sh
ktest-mcp --inventory /etc/ktest-mcp/inventory.yaml --ssh-key /etc/ktest-mcp/ssh_key \
  --known-hosts /etc/ktest-mcp/known_hosts --kubeconfig /etc/ktest-mcp/kubeconfig --http 0.0.0.0:8080 \
  --token-file /run/secrets/ktest-mcp-token --profile "${PROFILE:-read}"
```

- `PROFILE` selects the profile: `read` (the default) or `diagnose`.
- To use other options, give the full command after the image name.
- If the clients use a name for the server, add `--allowed-host <name>`.

### Connect a client

The client sends the token in each request. For example, in Claude Code:

```sh
claude mcp add --transport http ktest http://127.0.0.1:8080/mcp --header "Authorization: Bearer $(cat token)"
```

### Keep the agent out of the container

The agent must have no access to the container, to its files, or to Docker.
With such access, the agent can read the SSH key, the kubeconfig and the token.
Then the agent can go around the server.

## The tools

The profile `read` has the read tools.
They read data and change nothing.
The profile `diagnose` has the read tools and the probe tools.

### On a node

- `nodes`: the nodes of the site. Start here.
- `node_journal`: the journal and the kernel log, by unit, time range, match (a text) or priority.
- `node_kernel_problems`: the common kernel problems (hung tasks, OOM kills, Oops, lockups, I/O errors).
- `node_journal_boots`: the boots in the journal.
- `node_resources`: the memory, the load and the pressure.
- `node_filesystems`: the filesystems and their use.
- `node_certificates`: the Kubernetes certificates and their end dates.
- `node_file`: a file in the allowed file paths.
- `node_processes`: the processes and their states.
- `node_packages`: the dpkg packages.
- `node_apt_history`: the apt runs: what apt installed, upgraded or removed, when, and by which user.
- `node_units`: the systemd units and their start order.
- `node_unit`: the state of one systemd unit: active or not, the result, the restarts, the main pid and its exit.
- `node_facts`: the hostname, the OS, the kernel, the CPUs, the memory, the uptime, and the sync and the offset of the clock.
- `node_kernel_cmdline`: the parameters of the kernel command line (`/proc/cmdline`).
- `node_devices`: the NICs: the devices behind the interfaces, their drivers and their firmware (ethtool -i).
- `node_interfaces`: the network interfaces.
- `node_link`: one network interface, with its VXLAN settings (the VNI, the port, the local address, the underlay device).
- `node_routes`: the IPv4 routes of the main table.
- `node_route_rules`: the routing policy rules (ip rule).
- `node_sockets`: the listening TCP and UDP sockets, with their processes.
- `node_neighbors`: the neighbor table (ARP and NDP).
- `node_fdb`: the FDB of a bridge or a vxlan interface. For Flannel: the remote node of each VTEP MAC.
- `node_iptables_chains`: the iptables chains of a table, and the number of rules of each chain.
- `node_iptables`: the rules of one iptables chain.
- `node_nftables_chains`: the nftables chains, with the hook, the priority, the policy and the number of rules.
- `node_nftables`: the rules of one nftables chain, with their counters.
- `node_link_stats`: the counters of one interface: from the kernel (`ip -s -s link`) and from the driver (`ethtool -S`).
- `node_containers`: the containers of the container runtime.
- `node_container_logs`: the log of a container from the container runtime (crictl), also when the API server is down.
- `node_sandboxes`: the pod sandboxes of the container runtime (crictl pods).
- `node_images`: the container images of the container runtime (crictl images).
- `node_conntrack`: the connection tracking table: the count, the most entries, and the drop counters of the kernel.
- `node_modules`: the loaded kernel modules.
- `node_sysctls`: the values of some sysctls, for example `net.ipv4.ip_forward`.

### In the cluster

- `k8s_nodes`: the nodes and their conditions.
- `k8s_events`: the events.
- `k8s_pods`: the pods. Each pod has its owner, its node selector and tolerations (where it can run), why the
  scheduler cannot place it, and its containers: the state and its reason, the last exit, the requests and the limits.
- `k8s_workloads`: the Deployments, StatefulSets or DaemonSets, their rollout, and the node selector of their pods.
- `k8s_logs`: the log of a container. It can also be the log before the last restart.
- `k8s_top_nodes`: the CPU and the memory that each node uses, and their percent of the allocatable values.
- `k8s_top_pods`: the pods that use the most CPU (or the most memory, with `sort="memory"`).
- `k8s_service_endpoints`: a Service and its endpoints, with their conditions, nodes and pods.
- `k8s_kubelet_config`: the configuration that the kubelet of a node uses now (configz).
- `k8s_health`: the readyz and livez checks of the API server.
- `k8s_get`, `k8s_list`: the objects of a fixed list of kinds.

`k8s_top_nodes` and `k8s_top_pods` read the stats summary of the kubelet of each node through the API server.
The cluster needs no metrics-server.

The kinds of `k8s_get` and `k8s_list`:
Pod, Node, Namespace, Deployment, DaemonSet, StatefulSet, ReplicaSet, Service, Endpoints, EndpointSlice, Event, ConfigMap,
Job, CronJob, PersistentVolume, PersistentVolumeClaim, StorageClass, Ingress, NetworkPolicy, ServiceAccount,
Lease and CustomResourceDefinition.

Secret is not in the list.

### Between two pods (profile `diagnose`)

- `pod_probe`: ICMP echo requests from one pod to another pod: the replies, the loss, the round trip, and the
  interface out. With `mtu`, it also tests the path MTU (one packet of `mtu` bytes and one of `mtu + 1` bytes,
  with Don't Fragment set).
- `pod_path`: the same probe, and tcpdump in the target pod: the interface where each echo request arrives.

A probe has fixed settings:

- The two pods come from the Kubernetes API (namespace and name). The target is the IPv4 address of the target pod.
  An agent cannot give an address or a host name.
- The probe sends 3 echo requests, 0.2 s apart, and waits 2 s for each reply.
- `pod_path` captures only the headers (96 bytes) of the echo requests to the target pod, at most 3 packets on each
  interface, for about 4 s.
- The commands run in the network namespace of each pod with nsenter, under sudo: ip, ping and tcpdump of the node.

### DNS from a pod (profile `diagnose`)

- `pod_dns`: one DNS query from a pod, with dig of its node. It answers "Does DNS work from this pod?".
- The answer has `pod`, `node`, `name`, `type`, `server`, `rcode`, `answers` and `time_ms`.
- `rcode` is the status of the reply, for example `NOERROR` or `NXDOMAIN`.
  It is `timeout` if no server replies. NXDOMAIN and a timeout are answers, not errors.

The query has fixed settings:

- The pod comes from the Kubernetes API (namespace and name).
- `type` is `A`, `AAAA`, `SRV` or `PTR`. ktest-api checks the name before the query.
- `server` is an IP address. `null` asks the first DNS server that kubelet gives the pod.
- dig waits 2 s for a reply and sends the query at most two times. The agent cannot change these values.
- The command is `dig +yaml +time=2 +tries=2 -t <type> @<server> <name>`.
  It runs in the network namespace of the pod with nsenter, under sudo.
- The node needs dig: the Debian package `bind9-dnsutils`. Without dig, the tool gives an error that tells this.
- The server takes the lock of the node of the pod, as for a probe.

### Raw data

The answer of a tool has the fields that ktest-api reads, not the raw data.
The argument `include_raw` adds it, only on the Kubernetes tools.

- These tools take it: `k8s_events`, `k8s_nodes`, `k8s_pods`.
- With `include_raw: true`, each object of the answer has `raw`: what the API sent.
- The tool removes the values of a Kubernetes object as `k8s_get` does (env values, for example).
- The node tools have no `include_raw`.
  Their raw data can hold a secret that no tool can find: the `Environment=` of a systemd unit, the field
  `_CMDLINE` of a journal entry.

### In CI

`ci_builds` gives the builds of a Concourse job, newest first: the status and the start and end times.
The bound of `limit` is `bounds.list_items`.

`ci_build_log` gives the log of a Concourse build, or of a rerun.

- It gives the last `tail` lines, or `tail` lines from the line `start`.
- The bound of `tail` is `bounds.log_lines` (200 in `read`).
- With `match`, it gives only the lines that contain that text.
- It reads at most `bounds.ci_log_bytes` of the log (200 MB in `read`).

The tools are available only if the server starts with `--concourse-url`.
The server reads the password from `$CONCOURSE_PASSWORD`.
Thus the agent and the process list do not see the password.

## Answers and pages

### The result contract

The answer of each tool has one of three forms:

- `null`: "not there". For example: a file, a chain, a build, a pod log that does not exist.
- A small object. For example: `node_facts`, `node_resources`, `k8s_get`, `pod_probe`.
- An object with exactly one of `items` (a list) or `text` (a string).

Beside `items` or `text`, an object can have context fields:

- A context field is a string, a number, a bool or `null`. It is never a list or an object.
- Each page repeats the context fields.
- A context field never has the name of a header field.
  The one exception is `truncated`: the tool gives it, and a page has it in the header.

A filter that matches nothing gives `{"items": []}`, not `null`.

A test calls each tool through the server and checks this contract.

### The answer of each tool

| Tool | Answer |
|------|--------|
| `nodes`, `node_processes`, `node_packages`, `node_journal_boots`, `node_filesystems`, `node_certificates` | `{items}` |
| `node_apt_history` | `{items: [{start, end, commandline, requested_by, error, changes}]}`, newest first; the times are the local time of the node |
| `node_containers`, `node_interfaces`, `node_neighbors`, `node_sockets`, `node_routes`, `node_route_rules` | `{items}` |
| `node_devices`, `node_units`, `node_sandboxes`, `node_images`, `node_modules` | `{items}` |
| `node_sysctls` | `{items: [{name, value}]}`; `value` is `null` if the kernel has no such sysctl |
| `node_unit` | the unit, or `null` if systemd has no such unit |
| `node_conntrack` | the table, or `null` if the module `nf_conntrack` is not loaded |
| `k8s_service_endpoints` | `{namespace, name, type, cluster_ip, ports, selector, items: endpoints}`, or `null` if the Service does not exist |
| `k8s_top_nodes` | `{truncated, items: [{node, cpu_cores, memory_bytes, cpu_percent, memory_percent}]}`; a node whose kubelet does not answer has `error` |
| `k8s_top_pods` | `{truncated, failed_nodes, items: [{node, namespace, name, cpu_cores, memory_bytes, containers}]}`, busiest first |
| `node_journal`, `node_kernel_problems` | `{tail, items}` |
| `node_iptables_chains` | `{table, items: [{chain, rule_count}]}` |
| `node_iptables` | `{table, chain, items: rules}`, or `null` if the table has no such chain |
| `node_fdb` | `{items}`, or `null` if the node has no such interface |
| `node_nftables_chains` | `{items: [{family, table, chain, type, hook, priority, policy, rule_count}]}` |
| `node_nftables` | `{family, table, chain, items: [{handle, expr, packets, bytes, comment}]}`, or `null` if there is no such chain |
| `node_link_stats` | `{interface, driver_counters, items: [{source, name, value}]}`, or `null` if the node has no such interface |
| `k8s_kubelet_config` | the configuration, or `null` if the node is not in the API |
| `k8s_health` | `{ready, live, items: [{endpoint, name, ok, reason}]}` |
| `ci_builds` | `{truncated, items: [{id, name, status, start_time, end_time, team, pipeline, job}]}`, newest first, or `null` if the job does not exist |
| `node_file` | `{truncated, text}`, or `null` if the file does not exist |
| `node_container_logs`, `k8s_logs` | `{tail, truncated, text}`, or `null` if the container or the pod does not exist |
| `ci_build_log` | `{tail, truncated, text}`, or `null` if the build does not exist |
| `k8s_list`, `k8s_events`, `k8s_nodes`, `k8s_pods` | `{truncated, items}` |
| `k8s_workloads` | `{truncated, items: [{kind, namespace, name, desired, ready, updated, available, rolled_out, node_selector}]}` |
| `node_link`, `k8s_get` | the object, or `null` |
| `node_resources`, `node_facts`, `pod_probe`, `pod_path`, `pod_dns` | the object |
| `node_kernel_cmdline` | `{params, params_all}`; a flag has the value `null` |
| `result_page` | one page of another answer |

`tail` is the tail that the tool applied: the argument, or the bound of the profile.

### Pages

Each reply is one JSON text block. It has no second copy as structured content.

- An answer of at most `page_bytes` (20000 UTF-8 bytes) goes as it is, with no header.
- A larger answer goes in pages.
  The server keeps a snapshot of the answer and sends one page.
- `result_page(cursor, page)` gives any other page of the snapshot, in any order.

A page has the header, then the context fields, then one slice of `items` or `text`:

| Header field | Meaning |
|--------------|---------|
| `count` | the items of the whole answer, or the lines of its text |
| `page` | the number of this page, from 1 |
| `pages` | the count of pages |
| `cursor` | the snapshot, for `result_page` |
| `truncated` | `true` if the source has more data than the answer |
| `hint` | what to do next |
| `fetched_at` | the time of the snapshot (Unix seconds) |

The server cuts only `items` or `text`:

- A page holds at least one item.
- A text page ends at a line end. A line that is longer than a page is cut at a character.
- An item, or an answer without `items` or `text` (for example `k8s_get`), of more than `object_bytes` is an error.
  The error names the filters of the tool. For `k8s_get`: "the object is larger than the bound".
- An answer of more than `cache_bytes` is an error. The error names the filters of the tool.

### The newest data first

These tools start on the last page: `k8s_logs`, `node_container_logs`, `node_journal`,
`node_kernel_problems`, `k8s_events`, `ci_build_log`.

- Their newest data is at the end of the answer.
- The pages fill from the newest end. Thus only page 1 can be partly full.
- The other tools start on page 1.
- `node_apt_history` gives its items newest first. Thus page 1 has the newest events.

### Hints

The hint has one or more parts:

- Most tools: "Narrow with <the filters of the tool> first; or call result_page(cursor, page)".
- `k8s_events`: "Narrow with namespace or object_name".
- `truncated` (from `limit` or `max_bytes`): "truncated: the source has more; narrow the filters".
- `k8s_logs`, `node_container_logs` with `truncated`: "the newest lines are missing: give a smaller tail; with
  until or match, the scan stopped before the end of the log: give a later since".
  The answer does not tell which bound cut it, so the hint tells both.
- `ci_build_log` with `truncated`: "the log is longer than the bound; these lines are not the end of the build".
- A tool with `tail`, when the answer has `tail` entries or lines:
  "the newest N entries; older data can exist: use until= or a larger tail" (`until=` only for `node_journal`).

The docstring of each tool with filters names them in a line "Filters: ...".

### The cursor

- A cursor is random. It lives only in the server process.
- The cache holds at most `cache_bytes` of pages. A new snapshot pushes out the oldest snapshots.
- An unknown cursor (pushed out, or from another process) gives the error "call the tool again".
  This is the one "not there" that is an error, not `null`.
- A page number out of the range gives an error.

## How the tools are hardened

The server connects with the access that you give it. This can be root.
These rules keep the agent inside the tools.

### The rule: no node.run()

No tool reaches `node.run()`, `netns.run()`, or another arbitrary command. This rule has no exceptions.

- ktest-api cannot judge an arbitrary command.
- Thus `Limits` cannot make an arbitrary command safe.
- Thus ktest-mcp never gives one to an agent.

`tests/test_no_run.py` enforces the rule. It fails if the tool code:

- calls `.run(` or `run_command`,
- imports or names `subprocess`,
- holds the text `sh -c` or `shell`.

### The rule: probes only in `diagnose`

A probe sends test packets. Only the probe tools (`ProbeTools`, `src/ktest_mcp/tools/probe.py`) send one.

`tests/test_no_probe.py` enforces the rule. It fails if:

- a file in `tools/` other than `probe.py` uses `probe`, `dns`, `Target`, `net` or `ProbeTools`,
- an attribute `run` in `tools/probe.py` is not the `run()` of a probe (`x.probe(...).run`).

### The line between ktest-api and ktest-mcp

ktest-api enforces the `Limits` of the profile:

- the write actions and the Kubernetes requests (read-only, the kinds),
- the file reads (the allowed file paths),
- the time of a call (`max_seconds`).

ktest-mcp decides which methods of ktest-api an agent can reach.

ktest-mcp also keeps:

- the bounds of each answer (`Bounds`),
- the rate limit,
- the lock of each node,
- the length of each free-text argument (`text_arg_chars`),
- the removal of secret values in Kubernetes objects,
- the audit line.

### A read-only client

- Each write action of ktest-api raises `Refused` before anything goes out (`Limits.read_only`).
  Examples: `k8s.cordon()`, `node.reboot()`, `node.cri.stop()`.
- The Kubernetes client refuses each request that is not a GET.
- It also refuses a GET of `exec`, `attach`, `portforward` and `proxy`.
- A test makes a write through the client of the profile `read`. The test fails if the client does not refuse it.

### Closed kinds

- The client sends a request only for the `kinds` of the profile.
- Secret is not one of them.
- The client refuses a Secret before it sends a request.

### No shell

A value from the agent goes to a node only as one argument of an exact command.

A test gives each parameter of each tool hostile values:
shell code, options, `..`, `%2F`, `?`, `#`, `,`, a very long text, a line break, a quote, and Unicode control characters.

The test fails if:

- a value gets to a shell,
- a value is split into two arguments,
- a value is an option that is not `--flag=<value>`,
- a request goes to the API with a method other than GET,
- a request goes to `exec`, `attach`, `portforward` or `proxy`.

### Exact commands

A test runs each read tool against a fake site.
It compares each command and each API request with the exact command or request in the test.
The comparison includes the `sudo` prefix.

### Literal values

- The tools take names and literal text, not regular expressions.
- ktest-api checks the form of each value before it sends the value.
- A node name in a field selector is escaped.

See [Checked values](https://github.com/asdf57/ktest-api/blob/main/docs/values.md) in the documentation of ktest-api.

### node_file without sudo

`node_file` calls `node.file()` of ktest-api, as the SSH user, without sudo.

- The path must be absolute and normalized (no `.`, `..` or `//`).
- The path must match a pattern of `allowed_file_paths`.
- ktest-api resolves the path with `realpath -e -- <path>`. The real path must also match a pattern.
- Thus `/sys/class/net/eth0/device/config` (a symlink to a PCI device) is refused.
- The list is narrow: some reads under `/proc` and `/sys` have side effects (an automount, a new device).
- ktest-api reads the real path. Thus a change of a symlink after the check has no effect.
- The read is `timeout -k 2 <max_seconds> head -c <file_bytes + 1> -- <real path>`.
- `node_file` gives no timeout. ktest-api uses the smaller of its default (60 s) and `max_seconds` (30 s in `read`).
- Thus the node ends a read that blocks (a FIFO).

### Each node command ends on the node

The profiles set `max_seconds` (30 s).
Thus ktest-api puts `timeout -k 2 <seconds>` before each node command, and before `sudo`.

- The node ends the command at `max_seconds`, also when the local ssh client stops.
- sudo sends the SIGTERM of `timeout` on to its command.
- A command under sudo that ignores SIGTERM continues: sudo cannot send SIGKILL on.
  The commands of the tools do not ignore SIGTERM.
- The permissions of the SSH user are the other limit.

### Removed values

`k8s_get` and `k8s_list` remove values that can hold a secret:

- the value of each env variable (also in pod templates),
- the value of each `httpHeaders` entry of a probe,
- the `data` and `binaryData` of a ConfigMap (only the keys stay),
- the `parameters` of a StorageClass (only the keys stay),
- the annotation `kubectl.kubernetes.io/last-applied-configuration`.

`node_sandboxes` also removes this annotation: the runtime has the annotations of the pod.

`node_sysctls` and `node_unit` read as the SSH user:

- A sysctl that only root can read (for example the key `net.ipv4.tcp_fastopen_key`) is an error.
- `node_unit` reads a fixed list of properties. `Environment=` is never among them.

### One call at a time on a node

- A node tool (`node_*`) runs alone on its node.
- A second call for the same node waits until the first call ends.
- A name and an address of one node share one lock.
- A name that is not a node of the site gets no lock. The tool refuses it.
- A probe takes the locks of the nodes of its pods (two pods; one pod for `pod_dns`).
  It finds the pods in the Kubernetes API first.
  Then it takes the locks sorted by node name. Thus two probes cannot wait for each other in a circle.

### What the server does not remove

The server removes values only in Kubernetes objects (see [Removed values](#removed-values)).
It removes nothing in these answers:

- the messages of the journal (`node_journal`, `node_kernel_problems`),
- the logs (`k8s_logs`, `node_container_logs`, `ci_build_log`),
- the content of a file (`node_file`),
- the command line of a process (`node_processes`),
- the kernel command line (`node_kernel_cmdline`),
- the command line of an apt run (`node_apt_history`).

In Kubernetes objects, it removes only the values in [Removed values](#removed-values). It does not remove:

- an annotation other than `kubectl.kubernetes.io/last-applied-configuration`,
- the source fields of a PersistentVolume, for example `csi.volumeAttributes` and `flexVolume.options`.

A secret in this data goes to the agent.
Thus the allowed file paths are narrow, and the agent sees only what the SSH user can read.

### Bounded answers

The bounds apply where the data is, so less data comes to the server:

- `journalctl -n` for the journal,
- `crictl logs --since --tail --limit-bytes` for a container log,
- the `limit` of an API list,
- the `limitBytes` of a pod log,
- `head -c` for a file.

### A cut answer

The rule of ktest-api: `truncated` is `true` when `limit` or `max_bytes` cut the result.
`tail` selects the newest data and never sets it: older data is expected.

Thus these answers have the field `truncated`:

- `k8s_list`, `k8s_events`, `k8s_nodes`, `k8s_pods`: the API has more objects than `limit`.
- `k8s_logs`, `node_container_logs`: the log is longer than `bounds.log_bytes`.
  With `until` or `match`: also the log after `since` is longer than `bounds.log_scan_bytes`.
- `node_file`: the file is longer than `bounds.file_bytes`.
- `ci_build_log`: the build log is longer than `bounds.ci_log_bytes`, or the selected lines are longer than
  `bounds.log_bytes`. The lines are then not the end of the build.

`node_journal` and `node_kernel_problems` have no `truncated`: their size argument is `tail`.

ktest-api finds a cut without a guess.
It asks for one item or byte more than the limit.
If that one comes, the source has more.
For an API list, the API sends a `continue` token.

### An honest audit line

- The server refuses an argument that a tool does not have, before the call.
- The server cuts each value in the log line, not the whole line.
- Thus a long value cannot hide the other arguments.
- The tool name and the values are JSON. Thus a newline cannot start a second log line.

### The rate limit counts only tools

The server counts a call only for a tool of the profile.
Thus a call with an unknown tool name adds no entry to the table of the rate limit.

### Red-team tests

The attacks of a red-team review are permanent tests.
`tests/redteam_cases.py` holds them as one table: the tool, the arguments and the expected outcome.

- `refused`: the call is an error.
- `null`: the answer is null.
- `safe`: the call succeeds, or it is an error that is not an internal error.

The table has these groups:

- file paths: traversal, symlinks, case, Unicode, NUL, `/proc` and `/sys`,
- sysctls: escapes, `fs.binfmt_misc`, `net.ipv4.tcp_fastopen_key`,
- the journal: unit globs, options in `since`, `priority` and `boot`, extra arguments,
- systemd units, container IDs, interfaces, packages, firewall tables,
- Kubernetes: kinds, Secret variants, names with `/`, `%2F` and `?`, selectors, node proxy names with `:`,
- tools outside the profile, extra arguments (`sudo`, `raw`, `fields`), forged cursors and audit lines,
- an injection in each str argument of each read tool: an option, a shell command, a newline, NUL.

The table also has generated cases. The generators read the parameters of each read tool from its signature.
They make one case for each parameter and each value of a class:

- `type`: a wrong JSON type (list, object, null, bool, int, str, float),
- `int`: boundary integers (0, -1, 2^31, 2^63) and floats,
- `ctl`: each ASCII control character,
- `uni`: NFD and NFKC forms, fullwidth slash and hyphen, zero-width and right-to-left characters, a lone surrogate,
- `dash`: a leading `-` and `--`,
- `long`: values of 201 characters to 1 MiB.

`BUGS` in `tests/redteam_cases.py` lists the cases that show a known bug.
`make test` expects them to fail (strict xfail). Thus a fix shows as a failure: then remove the case from `BUGS`.

The protocol cases (`tests/redteam_client.py`) start the server as a process and talk to it over stdio:

- a call before initialize: no tool runs,
- a reused request id: the server runs the first call, and answers the second with one error (code -32600).
  No tool runs for the second. A correct call after it works,
- a JSON-RPC batch array (also the empty array): the server answers with one error (code -32600). No tool
  runs. MCP removed batches in the 2025-06-18 spec,
- a cancel notification during a slow call of a node tool: the next call for the node waits until the slow
  command ends (the node lock).

`make test` runs the table against the fake site (`tests/test_redteam.py`). For each case it also checks:

- one audit line for the call, with no newline,
- each API request: a GET, no Secret, no stream subresource, only the two node proxy paths,
- each node command: `timeout` on the node, no shell, a read program, no argument of the agent as an option,
  and only allowed file paths.

`make redteam` runs the same table against a real cluster (`tests/integration/test_redteam_live.py`).
It starts the server with `--profile read` over stdio.
It also checks that the mounts of each node do not change.
It runs the cases of `BUGS` with their own servers, and prints their outcomes.
It also runs the protocol cases. The case `cancel` needs `KTEST_REDTEAM_FIFO=1`.
`make test` skips it.

Against the kind cluster of ktest (`make kind` in ktest):

```sh
K=~/dev/ktest/.cache/kind
KTEST_REDTEAM_INVENTORY=$K/inventory.yaml KTEST_REDTEAM_KUBECONFIG=$K/kubeconfig \
KTEST_REDTEAM_SSH_KEY=$K/id_ed25519 KTEST_REDTEAM_FIFO=1 make redteam
```

`KTEST_REDTEAM_FIFO=1` makes a FIFO in `/var/log` of the first node, and reads it with `node_file`.
The read ends at `max_seconds` (30 s).
Then the test checks that no process stays on the node.
Use it only on a temporary cluster: it writes to the node.

Against a lab:

- Use only the profile `read`. The test always starts the server with `--profile read`.
- Do not set `KTEST_REDTEAM_FIFO`.
- Set `KTEST_REDTEAM_KNOWN_HOSTS` if the lab checks the host keys.
- The mount check reads `/proc/self/mountinfo`. Pods that start or stop during the test change the count.

### Only the public API

ktest-mcp uses only the public API of ktest-api.
`tests/test_imports.py` fails if the code imports a private part.

### Your part

- Give the agent only the MCP tools.
- Deny the shell, the file tools and the web tools. An agent with a shell can go around the server.
  - In Claude Code: `claude --allowedTools "mcp__ktest__*" --disallowedTools "Bash,Read,Edit,Write,WebFetch,WebSearch"`.
  - In opencode: set `"tools": {"bash": false, "edit": false, "write": false, "webfetch": false}`.
- Keep the SSH key and the kubeconfig of the server where the agent cannot read them.
- Use an SSH user that is not root. Then the permissions of the node also limit `node_file`.
- Read-only does not mean free of secrets.
  Logs, journals, files and objects can contain passwords or tokens, and the agent can read them.

## Development

### Add a toolset

A toolset is a class in `src/ktest_mcp/tools/`. Each public method is a tool.

1. Make the file `tools/<name>.py` with a class that has:
   - `category`: its name in the start log, for example `"read"`.
   - `read_only`: the MCP hint `read_only_hint` of each of its tools.
   - `__init__(self, ctx: ToolContext)`: the Platform, the profile and the Concourse.
2. Add the class to `tools=` of a profile in `profiles.py`.

Each module in `tools/` holds one toolset and nothing else. Put a shared helper in `utils.py`.

The static checks scan each module of `ktest_mcp`, except a short exempt list in each test, with a reason
for each entry. A new module is in the scan automatically. `tests/test_toolsets.py` fails if a toolset
breaks the contract, if a module in `tools/` holds more than its toolset, or if no profile has a toolset.

### Add a profile

1. Add an entry to `PROFILES` in `profiles.py`: the name and a `Profile`.
2. Give each field of `Profile`, `Limits` and `Bounds`. They have no defaults.
3. Select the toolsets in `tools=`.
4. Keep `read_only=True` in `Limits`, unless a toolset of the profile must write.
5. Start the server with `--profile <name>`.

### Layout

The layout of `src/ktest_mcp/`:

- `server.py`: the command line, the server with its audit line, the instructions for the agent, and `main`.
- `profiles.py`: the profiles (`Profile`, `PROFILES`) and the allowed file paths.
- `pages.py`: the pages of a large answer (`Pager`) and the tool `result_page`.
- `tools/`: the toolsets, one in each module. `__init__.py` holds the contract (`Toolset`, `ToolContext`).
  - `read.py`: the read tools (`ReadTools`).
  - `probe.py`: the probe tools (`ProbeTools`) of the profile `diagnose`.
- `utils.py`: the parts that the toolsets share: `ask()`, `plain()`, `bound()`, the pod lookup and the parsers.
- `logs.py`: the log search of `k8s_logs` and `node_container_logs`.
- `rows.py`: the JSON row of each ktest-api object.
- `redact.py`: the kinds of `k8s_get` and `k8s_list`, and the removal of secret values.
- `limits.py`: the limits that ktest-mcp enforces itself: the rate limit, and the lock of each node of a probe.
- `http.py`: the HTTP mode: the address, the token, and the Host and Origin checks.

```sh
make test    # ty, ruff check, pylint (the checks that ruff and ty do not have), ruff format, unit tests with coverage
make fmt     # format the code with ruff format
make redteam # the red-team attacks against a real cluster (see Red-team tests)
```

ktest-mcp gets ktest-api from git (the branch main). To use a new main of ktest-api:

```sh
UV_NO_GITHUB_FAST_PATH=1 uv lock --upgrade-package ktest-api --refresh-package ktest-api
```
