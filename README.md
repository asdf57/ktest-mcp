# ktest-mcp

ktest-mcp is an MCP server. It gives an agent tools for a Kubernetes site: the nodes over SSH, the
cluster through its API, and the logs of a Concourse build. The server is read-only by default. The
write tools are available only in the profile `k8s-write`.

ktest-mcp uses [ktest-api](https://github.com/asdf57/ktest-api), as
[ktest](https://github.com/asdf57/ktest) does. It uses only the public API of ktest-api.

ktest-mcp needs Python 3.12, an Ansible inventory, SSH access to the nodes, and a kubeconfig.

## Install

```sh
uv tool install git+ssh://git@github.com/asdf57/ktest-mcp.git
```

## Start the server

```sh
ktest-mcp --inventory hosts.yaml --kubeconfig kubeconfig                         # the profile read
ktest-mcp --inventory hosts.yaml --kubeconfig kubeconfig --profile k8s-write      # also the write tools
```

### Profiles

A profile holds each setting that decides what an agent may touch, and how much.

The server selects one profile at start (`--profile`).

The profile stays the same while the server runs.

The server writes the profile and the count of its tools to stderr at start.
For example: `profile read: 20 tools (20 read)` (without a Concourse).

| Setting                | `read` (default)                          | `k8s-write`                              |
|------------------------|-------------------------------------------|------------------------------------------|
| `tools`                | the read tools                            | the read tools and the write tools       |
| `read_only`            | `True`: the Kubernetes client refuses each change | `False`: the client sends the changes of the write tools |
| `file_dirs`            | `/etc/`, `/proc/`, `/sys/`, `/var/log/`   | the same                                 |
| `exclude_files`        | 20 globs: keys, kubeconfigs, `/etc/shadow*`, `/etc/sudoers*`, `/proc/*/environ`, `*secret*`, `*token*`, ... | the same |
| `read_kinds`           | each kind of `k8s_get` and `k8s_list` (no Secret) | the same                         |
| `protected_namespaces` | `kube-system`, `kube-public`, `kube-node-lease` | the same                           |
| `max_replicas`         | 10                                        | 10                                       |
| `max_entries`          | 1000                                      | 1000                                     |
| `max_lines`            | 2000                                      | 2000                                     |
| `max_items`            | 500                                       | 500                                      |
| `max_pod_log_bytes`    | 1 MiB                                     | 1 MiB                                    |
| `max_ci_log_bytes`     | 200 MB                                    | 200 MB                                   |
| `max_file_bytes`       | 65536                                     | 65536                                    |
| `rate_limit`           | none                                      | none                                     |

The meaning of each setting:

- `read_only`: the Kubernetes client of the server refuses each change.
  The server gives this setting to the Platform of ktest-api.
- `file_dirs`: `node_file` reads only under these directories.
- `exclude_files`: the globs of the files that `node_file` refuses.
- `read_kinds`: the kinds that `k8s_get` and `k8s_list` read.
- `protected_namespaces`: the write tools change no object in these namespaces.
- `max_replicas`: the most replicas that `k8s_scale` sets.
- `max_entries`, `max_lines`, `max_items`: the largest values that an agent can ask for.
- `max_pod_log_bytes`: the API sends at most this many bytes of a pod log.
- `max_ci_log_bytes`: `ci_build_log` stops reading a build log after this many bytes.
- `max_file_bytes`: the most bytes of a file in one answer of `node_file`.
- `rate_limit`: the most calls of each tool in each minute (a sliding window of 60 seconds).
  A call over the limit gets the error "rate limit: N calls per minute".

A tool call without a limit argument gets the `max_` setting of the profile.
The limit arguments are `max_items`, `max_rules`, `max_entries`, `tail` and `lines`.

Each entry of `PROFILES` gives each setting. The class `Profile` has no defaults.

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
- `--profile`: `read` (the default) or `k8s-write`.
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
tool to stderr: the tool, the arguments (at most 200 characters), the profile, `ok` or `error`, and
the size of the answer.

## Add the server to an agent

The client of the agent starts the server as a command and talks to it over stdio. Use the same
command and options in each client.

Claude Code:

```sh
claude mcp add ktest -- ktest-mcp --inventory /path/to/hosts.yaml --kubeconfig /path/to/kubeconfig
claude mcp add ktest-write -- ktest-mcp --inventory /path/to/hosts.yaml --kubeconfig /path/to/kubeconfig --profile k8s-write
```

To give an agent the write tools, give it a client entry with `--profile k8s-write`.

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

`PROFILE` selects the profile: `read` (the default) or `k8s-write`. To use other options, give the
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
  contain that text. It reads at most the `max_ci_log_bytes` of the profile. The tool is available only if the server
  starts with `--concourse-url` and `--concourse-user`. The server reads the password from
  `$CONCOURSE_PASSWORD`, so the agent and the process list do not see it.

The profile `k8s-write` also has the write tools. Each write tool makes one narrow change:

- `k8s_rollout_restart`: restart the pods of a Deployment, a StatefulSet or a DaemonSet, as
  `kubectl rollout restart` does.
- `k8s_scale`: set the replicas of a Deployment or a StatefulSet. The count must be from 0 to the `max_replicas` of the profile.
- `k8s_cordon`, `k8s_uncordon`: stop or let new pods on a node, as `kubectl cordon` and
  `kubectl uncordon` do.

`k8s_rollout_restart` and `k8s_scale` do not change objects in the `protected_namespaces` of the
profile. Each write tool has `read_only_hint=false` and `destructive_hint=true`. The client
then asks you before each call, unless you allow the tool.

## How the tools are hardened

The server connects with the access that you give it. This can be root. These rules keep the agent
inside the tools:

- **A read-only client in the profile read.** In the profile `read`, the Kubernetes client of the
  server is read-only (`read_only=True` of ktest-api). It refuses each request that is not a GET,
  and a GET of `exec`, `attach`, `portforward` and `proxy`. A test makes a write through the client
  of the profile `read`. The test fails if the write is not refused.
- **No shell.** A value from the agent goes to a node only as one argument of an exact command. A
  test gives each parameter of each tool hostile values: shell code, options, `..`, a very long
  text, a line break, a quote, and Unicode control characters. The test fails if a value gets to a
  shell or is split into two arguments.
- **Exact commands.** A test runs each read tool against a fake site. It compares each command with
  the exact command in the test, also the `sudo` prefix. It compares each request to the API server
  with the exact request. The test fails if a command or a request is different.
- **Literal values.** The tools take names and literal text, not regular expressions. ktest-api
  checks the form of each value before it sends the value. See
  [Checked values](https://github.com/asdf57/ktest-api/blob/main/docs/values.md) in the
  documentation of ktest-api.
- **node_file without sudo.** `node_file` reads with one command, `head -c <max_file_bytes + 1> -- <path>`, as
  the SSH user, without sudo. Before the read, it checks the path that the agent gives. The path must
  be absolute and normalized (no `.`, `..` or `//`), and under the `file_dirs` of the profile. The tool refuses the `exclude_files` of the profile. It also refuses files that do not
  end or that hold kernel data: `/proc/kmsg`, `/proc/<pid>/environ`, `/proc/<pid>/mem`,
  `/sys/kernel/tracing` and `/sys/kernel/debug`. A read stops after 10 seconds. If the node refuses
  the read, the agent gets "the node refuses: permission denied". The check does not follow
  symlinks. The permissions of the SSH user are the other limit. A root SSH user can read each file
  that `exclude_files` does not name, also through a symlink.
- **Closed kinds and removed values.** `k8s_get` and `k8s_list` read only the `read_kinds` of the
  profile. Secret is never a kind of the list.
  They remove the value of each env variable in a pod and in a pod template (the name and
  `valueFrom` stay). They give only the keys of the `data` and `binaryData` of a ConfigMap. They
  remove the annotation `kubectl.kubernetes.io/last-applied-configuration`.
- **One call at a time on a node.** A node tool (`node_*`) runs alone on its node. A second call for
  the same node waits until the first call ends. Thus heavy reads do not pile up on a node. Calls
  for different nodes run at the same time.
- **Limited answers.** Each tool limits its answer: the entries, the lines, the rules, the items,
  and the file size. Some limits apply where the data is, so less data comes to the server:
  `node_journal` reads only the newest `max_entries` entries (`journalctl -n`), `k8s_list`,
  `k8s_events`, `k8s_nodes` and `k8s_pods` ask the API for `max_items + 1` objects (`limit`), and
  the API sends at most `max_pod_log_bytes` of a pod log (`limitBytes`). `node_file` reads at most
  `max_file_bytes + 1` bytes (`head -c`).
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
- `tools.py`: the tools (`ReadTools`, `K8sWriteTools`).
- `files.py`: the fixed path rules of `node_file`: the files that do not end.
- `redact.py`: the kinds of `k8s_get` and `k8s_list`, and the removal of secret values.
- `limits.py`: the check of a limit, the rate limit, and the lock of each node.
- `http.py`: the HTTP mode: the address, the token, and the Host and Origin checks.

```sh
make test    # ty, pylint, ruff format, and the unit tests with coverage
make fmt     # format the code with ruff format
```

ktest-mcp gets ktest-api from git (the branch main). To use a new main of ktest-api:

```sh
UV_NO_GITHUB_FAST_PATH=1 uv lock --upgrade-package ktest-api --refresh-package ktest-api
```
