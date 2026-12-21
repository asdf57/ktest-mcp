# ktest-mcp

ktest-mcp is an MCP server.
It gives an agent read access to a Kubernetes site through [ktest-api](https://github.com/asdf57/ktest-api):

- the nodes, over SSH,
- the cluster, through its API,
- the builds of a Concourse job and the log of a build.

The agent gets only the tools of the server.
The server is the only access of the agent to the site.

- The server only reads. It has no tool that changes the site.
- The profile `diagnose` also sends test packets between two pods, and DNS queries from a pod.
  A probe changes no state.
- ktest-mcp uses only the public API of ktest-api, as [ktest](https://github.com/asdf57/ktest) does.

## Architecture

```text
                 You
                 │
                 ▼
┌─ Agent container ───────────────┐
│ MCP client                      │
│ only the ktest-mcp tools        │──── HTTPS ───► Model API
│ no SSH key, no kubeconfig       │
└────────────────┬────────────────┘
                 │ MCP over HTTP, with a token
                 │ (an internal network)
                 ▼
┌─ ktest-mcp container ───────────────────────┐
│ ktest-mcp      profile: one of three        │
│     │                                       │
│     ▼                                       │
│ ktest-api      enforces the Limits          │
│     ▲                                       │
│     ┆ reads                                 │
│ Secrets        SSH key, known_hosts,        │
│                kubeconfig, inventory        │
└──────┬────────────────────────┬─────────────┘
       │ SSH: fixed commands    │ HTTPS: read requests
       ▼                        ▼
     Nodes                Kubernetes API
```

- The agent is Claude Code or another MCP client. It has only the ktest-mcp tools.
- The agent has no SSH key and no kubeconfig. It has only the token of the server.
- The agent connects to ktest-mcp over MCP on HTTP, on an internal network.
- The agent has no route to the nodes or to the Kubernetes API.
- The profile of the server (read, diagnose or privileged-read) selects its fixed tools.
- ktest-api runs in the same process as ktest-mcp. It enforces the Limits of the profile.
- The secrets are the SSH key, known_hosts, the kubeconfig and the inventory.
- The secrets are only in the ktest-mcp container.
- ktest-api runs fixed commands on the nodes over SSH.
- ktest-api sends read requests to the Kubernetes API over HTTPS.

To set up the two containers, see [Run the server in a container](docs/running.md#run-the-server-in-a-container).

## Install

ktest-mcp needs:

- Python 3.12,
- an Ansible inventory of the nodes,
- SSH access to the nodes,
- a kubeconfig of the cluster.

```sh
uv tool install git+ssh://git@github.com/asdf57/ktest-mcp.git
```

## Start the server

```sh
ktest-mcp --inventory hosts.yaml --ssh-key ssh_key --kubeconfig kubeconfig
```

- `--inventory`: the Ansible inventory of the site.
- `--ssh-key`: the private key of the SSH user. Without it, the server uses `$KTEST_SSH_KEY`.
- `--kubeconfig`: the kubeconfig of the cluster.
- `--known-hosts FILE`: check the SSH host keys against this file. Without it, the server does not check them.
- The server uses stdio by default.
- The client of the agent starts the server and talks to it through a pipe.
- `--profile NAME` selects the profile.

There are three profiles:

- `read` (the default): the read tools. They change nothing.
- `diagnose`: the read tools and the probe tools. A probe changes no state.
- `privileged-read`: the read tools and `node_file_sudo` (a file as root). More paths, no redaction.

For all the options, HTTP mode and the audit line, see [Running the server](docs/running.md).

## Add the server to an agent

The client of the agent starts the server as a command, and talks to it over stdio.
Use the same command and options in each client.

If the client does not find `ktest-mcp`, give its full path (for example `~/.local/bin/ktest-mcp`).

### Claude Code

```sh
claude mcp add ktest -- ktest-mcp --inventory /path/to/hosts.yaml --ssh-key /path/to/ssh_key \
  --kubeconfig /path/to/kubeconfig
```

### opencode

In `opencode.json`:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "ktest": {
      "type": "local",
      "command": [
        "ktest-mcp",
        "--inventory", "/path/to/hosts.yaml",
        "--ssh-key", "/path/to/ssh_key",
        "--kubeconfig", "/path/to/kubeconfig"
      ]
    }
  }
}
```

### Codex

In `~/.codex/config.toml`:

```toml
[mcp_servers.ktest]
command = "ktest-mcp"
args = [
  "--inventory", "/path/to/hosts.yaml",
  "--ssh-key", "/path/to/ssh_key",
  "--kubeconfig", "/path/to/kubeconfig",
]
```

### Cursor and Claude Desktop

In the MCP settings file (Cursor: `~/.cursor/mcp.json`; Claude Desktop: `claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "ktest": {
      "command": "ktest-mcp",
      "args": [
        "--inventory", "/path/to/hosts.yaml",
        "--ssh-key", "/path/to/ssh_key",
        "--kubeconfig", "/path/to/kubeconfig"
      ]
    }
  }
}
```

### From a checkout

To start the server from a checkout of ktest-mcp without an install, use this command in place of `ktest-mcp`:

```sh
uv run --directory /path/to/ktest-mcp ktest-mcp --inventory /path/to/hosts.yaml \
  --ssh-key /path/to/ssh_key --kubeconfig /path/to/kubeconfig
```

### Over HTTP

To connect a client to a server in a container, see [Connect a client](docs/running.md#connect-a-client).

## Ask questions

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

For the list of the tools, see [The tools](docs/tools.md).

## Hardening

The server connects with the access that you give it. This can be root.
These rules keep the agent inside the tools:

- No tool runs an arbitrary command (`node.run()`). This rule has no exceptions.
- Only the profile `diagnose` has probes.
- The client is read-only: ktest-api refuses each write action, and the Kubernetes client sends only GET.
- The client refuses each kind that is not in the profile. Secret is never one of them.
- A value from the agent goes to a node only as one argument of an exact command. There is no shell.
- `node_file` reads only the allowed file paths, without sudo.
- Only `node_file_sudo` of the profile `privileged-read` reads a file with sudo. `test_no_sudo.py` enforces it.
- Each node command ends on the node at `max_seconds`.
- `k8s_get` and `k8s_list` remove values that can hold a secret (not in `privileged-read`).
- Each answer has bounds, and each tool has a rate limit.
- The audit line shows each call on one line.
- `make test` runs the attacks of the red-team tests against a fake site.

Your part:

- Give the agent only the MCP tools.
- Keep the SSH key and the kubeconfig where the agent cannot read them.
- Read-only does not mean free of secrets. Logs, files and objects can contain passwords or tokens.

For the full rules, see [How the tools are hardened](docs/hardening.md).

## Documentation

- [Running the server](docs/running.md): the options, HTTP mode, the audit line, and the container.
- [Profiles](docs/profiles.md): the profiles, the allowed paths, the limits, the bounds and the rate limit.
- [The tools](docs/tools.md): each tool, on a node, in the cluster, between two pods, and in CI.
- [Answers and pages](docs/answers.md): the form of each answer, the pages, the hints and the cursor.
- [How the tools are hardened](docs/hardening.md): the rules, what the server does not remove, and the red-team tests.
- [Development](docs/development.md): add a toolset or a profile, the layout and the make targets.

## Development

```sh
make test    # the static checks and the unit tests
make redteam # the red-team attacks against a real cluster
```

For more, see [Development](docs/development.md).
