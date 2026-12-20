# ktest-mcp

ktest-mcp is an MCP server. It gives an agent tools for a Kubernetes site: the nodes over SSH, the
cluster through its API, and the logs of a Concourse build. The server only reads.

ktest-mcp uses [ktest-api](https://github.com/asdf57/ktest-api), as
[ktest](https://github.com/asdf57/ktest) does. It uses only the public API of ktest-api.

ktest-mcp needs Python 3.12, an Ansible inventory, SSH access to the nodes, and a kubeconfig.

## Install

```sh
uv tool install git+ssh://git@github.com/asdf57/ktest-mcp.git
```

## Start the server

```sh
ktest-mcp --inventory hosts.yaml --kubeconfig kubeconfig        # the profile read
```

### Profiles

A profile holds each setting that decides what an agent may touch, and how much.

The server selects one profile at start (`--profile`).

The profile stays the same while the server runs.

The server writes the profile and the count of its tools to stderr at start.
For example: `profile read: 20 tools (20 read)` (without a Concourse).

A profile has three settings:

- `tools`: the tool classes. ktest-mcp decides which methods of ktest-api an agent can reach.
- `limits`: a `ktest_api.Limits`. ktest-api enforces it. A refused call raises `Refused`, and nothing is sent.
- `rate_limit`: the most calls of each tool in each minute (a sliding window of 60 seconds).

Today there is one profile: `read`.

| Setting | `read` |
|---------|--------|
| `tools` | the read tools |
| `limits.read_only` | `True`: the Kubernetes client refuses each change, and `exec`, `attach`, `portforward`, `proxy` |
| `limits.kinds` | each kind of `k8s_get` and `k8s_list` (no Secret) |
| `limits.allowed_file_paths` | see the list below |
| `limits.max_file_bytes` | 65536 |
| `limits.max_items` | 500 |
| `limits.max_entries` | 1000 |
| `limits.max_log_bytes` | 1 MiB |
| `limits.max_seconds` | 30 |
| `rate_limit` | none |

The `allowed_file_paths` of `read` (fnmatch patterns; `*` also matches `/`):

```
/etc/os-release                /usr/lib/os-release           /etc/hosts
/etc/hostname
/etc/resolv.conf               /run/systemd/resolve/resolv.conf
/run/systemd/resolve/stub-resolv.conf
/etc/cni/net.d/*.conflist      /etc/cni/net.d/*.conf
/etc/containerd/config.toml    /etc/systemd/system/*.service /var/log/*
/proc/meminfo                  /proc/loadavg                 /proc/cpuinfo
/proc/pressure/*               /proc/sys/net/ipv4/ip_*       /proc/sys/net/ipv4/conf/*
/proc/sys/net/ipv6/conf/*      /proc/sys/net/core/*          /proc/sys/net/netfilter/*
/proc/sys/net/bridge/*         /sys/class/net/*              /sys/devices/virtual/net/*
/sys/devices/pci*/net/*        /sys/devices/system/cpu/online /sys/fs/cgroup/*
```

The meaning of each limit:

- `max_file_bytes`: the most bytes of a file in one answer of `node_file`.
- `max_items`: the most objects in one answer of `k8s_list`, `k8s_events`, `k8s_nodes` and `k8s_pods`.
- `max_entries`: the most journal entries that a node sends (`journalctl -n`).
- `max_log_bytes`: the most bytes of a pod log (`limitBytes`).
- `max_seconds`: the longest time of each node command and each API request.

A tool call with a larger limit argument, or with no limit argument, gets the limit of the profile.
The limit arguments are `max_items` and `max_entries`.

A call over the `rate_limit` gets the error "rate limit: N calls per minute".

Each entry of `PROFILES` gives each setting and each field of `Limits`. The class `Profile` has no defaults.

To add or change a profile, edit `src/ktest_mcp/profiles.py`.

### Options

- `--inventory`: the Ansible inventory of the nodes. This option is necessary.
- `--user`, `--ssh-key`: the SSH user and its private key. The default user comes from the
  inventory. The default key is `$KTEST_SSH_KEY`; without it, SSH uses the agent.
- `--known-hosts FILE`: SSH checks the host key of each node against this known_hosts file. It
  refuses a node that is not in the file, or that has a different key. Without this option, SSH does
  not check the host keys.
- `--kubeconfig`, `--context`: the cluster. `--kubeconfig` is necessary. The default context is the
  `current-context` of the kubeconfig.
- `--concourse-url`, `--concourse-user`, `--concourse-team`: the Concourse for the tool
  `ci_build_log`.
- `--profile`: `read` (the default and today the only profile).
- `--http HOST:PORT`: serve MCP over HTTP (the streamable HTTP transport of MCP) at
  `http://HOST:PORT/mcp`, not over stdio. `--http 8080` uses the host `127.0.0.1`. Without
  `--http`, the server uses stdio.
- `--token-file PATH`: with `--http`, each request must send the token in this file as
  `Authorization: Bearer <token>`. Else the server answers 401 and runs no tool. Only the owner of
  the file may have access to it (for example mode 600). Else the server does not start. A host that
  is not loopback (for example `0.0.0.0`) needs a token file.
- `--allowed-host NAME`: with `--http`, a host name or address (without a port) that the clients
  use for the server. The server refuses a request with a `Host` header for another host (421), and
  a request with an `Origin` header for another host (403). Thus a web page in a browser cannot
  call the server (DNS rebinding). The bind host and the localhost forms are always allowed. Give
  the option one time for each name.

`python -m ktest_mcp` is the same as `ktest-mcp`. The server writes a log line for each call of a
tool to stderr: the tool, the arguments (each value at most 60 characters), the count of unknown
arguments, the profile, `ok` or `error`, and the size of the answer. The server refuses an argument
that the tool does not have.

## Add the server to an agent

The client of the agent starts the server as a command and talks to it over stdio. Use the same
command and options in each client.

Claude Code:

```sh
claude mcp add ktest -- ktest-mcp --inventory /path/to/hosts.yaml --kubeconfig /path/to/kubeconfig
```

opencode, in `opencode.json`:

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

Codex, in `~/.codex/config.toml`:

```toml
[mcp_servers.ktest]
command = "ktest-mcp"
args = ["--inventory", "/path/to/hosts.yaml", "--kubeconfig", "/path/to/kubeconfig"]
```

Cursor and Claude Desktop, in their MCP settings file:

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

To start the server from a checkout of ktest-mcp, without an install, use this command in place of
`ktest-mcp`:

```sh
uv run --directory /path/to/ktest-mcp ktest-mcp --inventory /path/to/hosts.yaml --kubeconfig /path/to/kubeconfig
```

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

## Run the server in a container

Only the HTTP mode needs a token.

The local setup (stdio) needs no token: the client starts the server and talks to it through a pipe.

The `Dockerfile` makes an image that serves MCP over HTTP on port 8080. One container serves one
profile. For two profiles, run two containers with different ports and different tokens.

Build the image. Give your user ID, so that the container user can read the files that you mount:

```sh
docker build --build-arg UID="$(id -u)" -t ktest-mcp .
```

Make a token file that only you can read:

```sh
head -c 32 /dev/urandom | base64 > token
chmod 600 token
```

Make a known_hosts file with the host key of each node. The container uses
`StrictHostKeyChecking=yes`: it refuses a node that is not in the file. Copy the lines of the nodes
from a known_hosts file that you trust:

```sh
for node in node1 node2; do ssh-keygen -F "$node" -f ~/.ssh/known_hosts | grep -v '^#'; done > known_hosts
```

Or get the keys with `ssh-keyscan node1 node2 > known_hosts`. Then compare each fingerprint
(`ssh-keygen -lf known_hosts`) with the fingerprint on the node (`ssh-keygen -lf
/etc/ssh/ssh_host_ed25519_key.pub`). For a node on a port other than 22, the line starts with
`[address]:port`.

Run the container. Mount the inventory, the SSH key, the known_hosts file, the kubeconfig and the
token read-only, at the paths of the command of the image:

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

`PROFILE` selects the profile: `read` (the default). To use other options, give the
full command after the image name. If the clients use a name for the server, add
`--allowed-host <name>`.

The client sends the token in each request. For example, in Claude Code:

```sh
claude mcp add --transport http ktest http://127.0.0.1:8080/mcp --header "Authorization: Bearer $(cat token)"
```

The agent must have no access to the container, to its files, or to Docker. With access to one of
them, the agent can read the SSH key, the kubeconfig and the token, and go around the server.

## The tools

The profile `read` has the read tools. They read data and change nothing:

- On a node: the journal and the kernel log by time range or by text, the common kernel problems,
  the boots, the memory, the load and the pressure, the filesystems, the Kubernetes certificates,
  files, the processes and their states, the packages, the systemd units and their start order,
  the network interfaces, the iptables rules, and the containers.
- In the cluster: the nodes and their conditions, the events, the pods, and the pod logs. A pod log
  can also be the log before the last restart. `k8s_get` and `k8s_list` read the objects of a fixed
  list of kinds: Pod, Node, Namespace, Deployment, DaemonSet, StatefulSet, ReplicaSet, Service,
  Endpoints, Event, ConfigMap, Job, CronJob, PersistentVolume, PersistentVolumeClaim, StorageClass,
  Ingress, NetworkPolicy, ServiceAccount, Lease and CustomResourceDefinition. Secret is not in the
  list.
- In CI: the log of a Concourse build or of a rerun (`ci_build_log`). The tool gives the last
  `lines` lines, or `lines` lines from the line `start`. With `match`, it gives only the lines that
  contain that text. It reads at most 200 MB of the log. The tool is available only if the server
  starts with `--concourse-url` and `--concourse-user`. The server reads the password from
  `$CONCOURSE_PASSWORD`, so the agent and the process list do not see it.

## How the tools are hardened

The server connects with the access that you give it. This can be root. These rules keep the agent
inside the tools:

- **No node.run().** No tool reaches `node.run()` or another arbitrary command.
  ktest-api cannot judge an arbitrary command, so Limits cannot make it safe.
  Thus ktest-mcp never gives one to an agent.
  `tests/test_no_run.py` fails if the tool code calls `.run(`, `run_command` or `subprocess`, or holds `sh -c` or `shell`.
- **The line between ktest-api and ktest-mcp.** ktest-api enforces the `Limits` of the profile: the Kubernetes requests, the file reads, the sizes and the times.
  ktest-mcp decides which methods of ktest-api an agent can reach.
  ktest-mcp keeps the rate limit, the lock of each node, the length of a search text and the removal of secret values.
- **A read-only client.** The Kubernetes client refuses each request that is not a GET (`Limits.read_only`).
  It also refuses a GET of `exec`, `attach`, `portforward` and `proxy`.
  A test makes a write through the client of the profile `read`, and fails if the write is not refused.
- **Closed kinds.** The client sends a request only for the `kinds` of the profile. Secret is not one of them.
  The client refuses a Secret before it sends a request.
- **No shell.** A value from the agent goes to a node only as one argument of an exact command.
  A test gives each parameter of each tool hostile values: shell code, options, `..`, `%2F`, `?`, `#`, `,`, a very long text, a line break, a quote, and Unicode control characters.
  The test fails if a value gets to a shell, is split into two arguments, or is an option that is not `--flag=<value>`.
  The test also fails if a request goes to the API with a method other than GET, or to `exec`, `attach`, `portforward` or `proxy`.
- **Exact commands.** A test runs each read tool against a fake site.
  It compares each command and each API request with the exact command or request in the test, also the `sudo` prefix.
- **Literal values.** The tools take names and literal text, not regular expressions.
  ktest-api checks the form of each value before it sends the value.
  A node name in a field selector is escaped. See
  [Checked values](https://github.com/asdf57/ktest-api/blob/main/docs/values.md) in the
  documentation of ktest-api.
- **node_file without sudo.** `node_file` calls `node.file()` of ktest-api, as the SSH user, without sudo.
  The path must be absolute and normalized (no `.`, `..` or `//`), and match an `allowed_file_paths` pattern.
  ktest-api resolves the path with `realpath -e -- <path>`, and the real path must also match a pattern.
  Thus `/sys/class/net/eth0/device/config` (a symlink to a PCI device) is refused.
  The list is narrow: some reads under `/proc` and `/sys` have side effects (an automount, a new device).
  The read is `timeout -k 2 10 head -c <max_file_bytes + 1> -- <path>`: the node ends a read that blocks (a FIFO).
  The permissions of the SSH user are the other limit.
- **Removed values.** `k8s_get` and `k8s_list` remove the value of each env variable and of each `httpHeaders` entry of a probe (also in pod templates).
  They give only the keys of the `data` and `binaryData` of a ConfigMap, and of the `parameters` of a StorageClass.
  They remove the annotation `kubectl.kubernetes.io/last-applied-configuration`.
- **One call at a time on a node.** A node tool (`node_*`) runs alone on its node.
  A second call for the same node waits until the first call ends.
  A name that is not a node of the site gets no lock: the tool refuses it.
- **Limited answers.** The limits apply where the data is, so less data comes to the server:
  `journalctl -n`, the `limit` of an API list, the `limitBytes` of a pod log, and `head -c` of a file.
- **An honest audit line.** The server refuses an argument that a tool does not have, before the call.
  It cuts each value in the log line, not the whole line. Thus a long value cannot hide the other arguments.
- **Only the public API.** ktest-mcp uses only the public API of ktest-api. A test fails if the
  code imports a private part.

Your part:

- Give the agent only the MCP tools. Deny the shell, the file tools and the web tools. An agent with
  a shell can go around the server. For example, in Claude Code:
  `claude --allowedTools "mcp__ktest__*" --disallowedTools "Bash,Read,Edit,Write,WebFetch,WebSearch"`.
  In opencode, set `"tools": {"bash": false, "edit": false, "write": false, "webfetch": false}`.
- Keep the SSH key and the kubeconfig of the server where the agent cannot read them.
- Use an SSH user that is not root. Then the permissions of the node also limit `node_file`.
- Read-only does not mean free of secrets. Logs, journals, files and objects can contain passwords
  or tokens, and the agent can read them.

## Development

Layout of `src/ktest_mcp/`:

- `server.py`: the command line, the server with its audit line, and `main`.
- `profiles.py`: the profiles (`Profile`, `PROFILES`): each setting that decides what an agent may touch.
- `tools.py`: the tools (`ReadTools`).
- `redact.py`: the kinds of `k8s_get` and `k8s_list`, and the removal of secret values.
- `limits.py`: the limits that ktest-mcp enforces itself: the rate limit, and the lock of each node.
- `http.py`: the HTTP mode: the address, the token, and the Host and Origin checks.

```sh
make test    # ty, pylint, ruff format, and the unit tests with coverage
make fmt     # format the code with ruff format
```

ktest-mcp gets ktest-api from git (the branch main). To use a new main of ktest-api:

```sh
UV_NO_GITHUB_FAST_PATH=1 uv lock --upgrade-package ktest-api --refresh-package ktest-api
```
