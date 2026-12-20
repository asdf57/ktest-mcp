# ktest-mcp

ktest-mcp is an MCP server. It gives an agent tools for a Kubernetes site: the nodes over SSH, the
cluster through its API, and the logs of a Concourse build. The server is read-only by default. A
write tool is available only if you name it when the server starts.

ktest-mcp uses [ktest-api](https://github.com/asdf57/ktest-api), as
[ktest](https://github.com/asdf57/ktest) does. It uses only the public API of ktest-api.

ktest-mcp needs Python 3.12, an Ansible inventory, SSH access to the nodes, and a kubeconfig.

## Install

```sh
uv tool install git+ssh://git@github.com/asdf57/ktest-mcp.git
```

## Start the server

```sh
ktest-mcp --inventory hosts.yaml                                     # read-only
ktest-mcp --inventory hosts.yaml --allow-write k8s_rollout_restart   # one write tool
```

The options:

- `--inventory`: the Ansible inventory of the nodes. This option is necessary.
- `--user`, `--ssh-key`: the SSH user and its private key. The default user comes from the
  inventory.
- `--kubeconfig`, `--context`: the cluster. The default kubeconfig is `$KUBECONFIG`, then
  `~/.kube/config`.
- `--concourse-url`, `--concourse-user`, `--concourse-team`: the Concourse for the tool
  `ci_build_log`.
- `--allow-write <tool>`: make this write tool available. Give the option one time for each tool.

`python -m ktest_mcp` is the same as `ktest-mcp`. The server writes a log line for each call to
stderr.

## Add the server to an agent

The client of the agent starts the server as a command and talks to it over stdio. Use the same
command and options in each client.

Claude Code:

```sh
claude mcp add ktest -- ktest-mcp --inventory /path/to/hosts.yaml
```

opencode, in `opencode.json`:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "ktest": {
      "type": "local",
      "command": ["ktest-mcp", "--inventory", "/path/to/hosts.yaml"]
    }
  }
}
```

Codex, in `~/.codex/config.toml`:

```toml
[mcp_servers.ktest]
command = "ktest-mcp"
args = ["--inventory", "/path/to/hosts.yaml"]
```

Cursor and Claude Desktop, in their MCP settings file:

```json
{
  "mcpServers": {
    "ktest": {
      "command": "ktest-mcp",
      "args": ["--inventory", "/path/to/hosts.yaml"]
    }
  }
}
```

To start the server from a checkout of ktest-mcp, without an install, use this command in place of
`ktest-mcp`:

```sh
uv run --directory /path/to/ktest-mcp ktest-mcp --inventory /path/to/hosts.yaml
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

## The tools

The read tools read data. They change nothing.

- On a node: the journal and the kernel log by time range or by text, the common kernel problems,
  the boots, the memory, the load and the pressure, the filesystems, the Kubernetes certificates,
  files, the processes and their states, the packages, the systemd units and their start order,
  the network interfaces, the iptables rules, and the containers.
- In the cluster: the nodes and their conditions, the events, the objects, the pods, and the pod
  logs. A pod log can also be the log before the last restart.
- In CI: the log of a Concourse build or of a rerun (`ci_build_log`). The tool gives the last
  `lines` lines, or `lines` lines from the line `start`. With `match`, it gives only the lines that
  contain that text. It reads 200 MB of a log at most. The tool is available only if the server
  starts with `--concourse-url` and `--concourse-user`. The server reads the password from
  `$CONCOURSE_PASSWORD`, so the agent and the process list do not see it.

The write tools change the site. Each write tool makes one narrow change:

- `k8s_rollout_restart`: restart the pods of a Deployment, a StatefulSet or a DaemonSet, as
  `kubectl rollout restart` does.

A write tool is available only if `--allow-write` names it. An unknown name stops the server at
start. Each write tool has `read_only_hint=false` and `destructive_hint=true`. The client then asks
you before each call, unless you allow the tool. To give an agent its own set of tools, give it its
own client entry with its own options.

## How the tools are hardened

The server connects with the access that you give it. This can be root. These rules keep the agent
inside the tools:

- **No shell.** A value from the agent goes to a node only as one argument of an exact command. A
  test gives each tool values that contain shell code and options. The test fails if a value gets
  to a shell.
- **Literal values.** The tools take names and literal text, not regular expressions. ktest-api
  checks the form of each value before it sends the value. See "Checked values" in the
  documentation of ktest-api.
- **Read tools only read.** A test runs each read tool against a fake site, also with hostile
  values. The test fails if a read tool sends a request other than GET to the API server. The test
  also fails if a read tool sends a command that is not on a fixed list of read commands (`cat`,
  `journalctl`, `iptables-save`, `systemctl show`, and others).
- **No secrets.** `node_file` reads only under `/etc`, `/proc`, `/sys` and `/var/log`, after it
  follows the symlinks. It refuses the files that can hold a secret: keys, kubeconfigs,
  `/etc/shadow`, `/etc/sudoers*`, `/proc/<pid>/environ`, and others (`SECRET_FILES`). `k8s_get` and
  `k8s_list` refuse Secrets.
- **Limited answers.** Each tool limits its answer: the entries, the lines, the rules, the items,
  and the file size.
- **Only the public API.** ktest-mcp uses only the public API of ktest-api. A test fails if the
  code imports a private part.

Your part:

- Give the agent only the MCP tools. Deny the shell, the file tools and the web tools. An agent with
  a shell can go around the server. For example, in Claude Code:
  `claude --allowedTools "mcp__ktest__*" --disallowedTools "Bash,Read,Edit,Write,WebFetch,WebSearch"`.
  In opencode, set `"tools": {"bash": false, "edit": false, "write": false, "webfetch": false}`.
- Keep the SSH key and the kubeconfig of the server where the agent cannot read them.
- Read-only does not mean free of secrets. Logs, journals and ConfigMaps can contain passwords or
  tokens, and the agent can read them.

## Development

```sh
make test    # ty, pylint, ruff format, and the unit tests with coverage
make fmt     # format the code with ruff format
```

ktest-mcp gets ktest-api from git (the branch main). To use a new main of ktest-api:

```sh
UV_NO_GITHUB_FAST_PATH=1 uv lock --upgrade-package ktest-api --refresh-package ktest-api
```
