# ktest-mcp

ktest-mcp is an MCP server that gives an agent tools on a Kubernetes site: the nodes over SSH, the
cluster through its API, and the logs of a Concourse build. The server is read-only by default. A
write tool exists only if you name it when the server starts.

ktest-mcp is a consumer of [ktest-api](https://github.com/asdf57/ktest-api), as
[ktest](https://github.com/asdf57/ktest) is. It uses only the public API of ktest-api.

ktest-mcp needs a kubeconfig, SSH access to the nodes, an Ansible inventory, and Python 3.12.

## Install

```sh
uv tool install git+ssh://git@github.com/asdf57/ktest-mcp.git
```

## Read-only access for an agent

An agent reads a site through the server. The server is the limit: the agent gets only its tools,
and each tool is hardened.

![An agent finds why pods on beelink stay Terminating, with the read-only MCP tools](docs/agent-debug.gif)

The GIF replays a real run on the lab. 80 pods on beelink stayed Terminating after a scale-down. The
agent found the cause: the CNI DEL calls wait in a queue for the xtables lock, and a large NAT table
makes each call slow. The agent had only the MCP tools: no shell, no web.
To pause and rewind, open the video: [docs/agent-debug.mp4](docs/agent-debug.mp4).

## The server

```sh
ktest-mcp --inventory hosts.yaml                                     # read-only
ktest-mcp --inventory hosts.yaml --allow-write k8s_rollout_restart   # one write tool
```

The options:

- `--inventory`: the Ansible inventory of the nodes. This option is necessary.
- `--user`, `--ssh-key`: the SSH user (default: from the inventory) and its private key.
- `--kubeconfig`, `--context`: the cluster. The default kubeconfig is `$KUBECONFIG`, then
  `~/.kube/config`.
- `--concourse-url`, `--concourse-user`, `--concourse-team`: a Concourse for the tool `ci_build_log`.
- `--allow-write <tool>`: offer this write tool.

`python -m ktest_mcp` is the same as `ktest-mcp`.

The read tools (`ReadTools`) read:
- on a node: the journal and the kernel log (as dmesg) by time range or text, a short form for common
  kernel problems, the boots, memory, load and pressure, filesystems, Kubernetes certificates, files,
  processes with their state, packages, systemd units with their start order, network interfaces,
  iptables rules, and containers;
- in the cluster: the nodes with their conditions, events, objects, pods, and pod logs (also the log
  before a restart);
- in CI: the log of a Concourse build or rerun (`ci_build_log`). This tool exists only if the server
  starts with `--concourse-url` and `--concourse-user`. The password comes from
  `$CONCOURSE_PASSWORD`, so the agent and the process list do not see it.

The write tools (`WriteTools`) change the site. Each does one narrow change:

- `k8s_rollout_restart`: restart the pods of a Deployment, StatefulSet or DaemonSet, as
  `kubectl rollout restart` does.

The server offers a write tool only if `--allow-write <tool>` names it. Give the option once for each
tool. An unknown name stops the server at start. A write tool has `read_only_hint=false` and
`destructive_hint=true`, so the client asks you before each call unless you allow the tool. A
profile for an agent is its launch command: one `claude mcp add` entry with the options of that
agent.

The log of each call goes to stderr.

## Concourse build logs

The tool `ci_build_log` gives the log of a Concourse build to an agent: the last `lines` lines, or
`lines` lines from line `start`, and with `match` only the lines that contain a text. The tool reads
at most 200 MB of a log. In the video below, a CI job deploys `shop/web` on kind and fails. The agent
starts from the build log, finds the pods and the `FailedMount` events, and compares the hostPath
file on the two nodes. The config file exists only on the control-plane node. The agent had only the
read-only MCP tools.

![An agent debugs a failed Concourse build with the read-only MCP tools](docs/ci-debug.gif)

To pause and rewind, open the video: [docs/ci-debug.mp4](docs/ci-debug.mp4).

## How the tools are hardened

The server connects with the access that you give it, also root. These rules keep the agent inside
the tools:

- **No shell.** A value of the agent goes to a node only as one argument of an exact command (a
  list). A test gives each tool a value with shell code and options in it, and fails if the value
  reaches a shell.
- **Literal values.** The tools take names and literal text, not regular expressions. ktest-api
  checks the form of each value before it sends it (see "Checked values" in the README of
  ktest-api).
- **Read tools only read.** A test runs each read tool, also with hostile values, against a fake
  site. It fails if a read tool sends a call other than GET to the API server, or a command that is
  not on a fixed list of read commands (`cat`, `journalctl`, `iptables-save`, `systemctl show`, ...).
- **No secrets.** `node_file` reads only under `/etc`, `/proc`, `/sys` and `/var/log`, after it
  follows the symlinks. It refuses files that can hold a secret: keys, kubeconfigs, `/etc/shadow`,
  `/etc/sudoers*`, `/proc/<pid>/environ` and others (`SECRET_FILES`). `k8s_get` and `k8s_list`
  refuse Secrets.
- **Limited answers.** Each tool cuts its answer: entries, lines, rules, items and file size.

Your part:

- Give the agent only the MCP tools. Deny the shell, the file tools and the web, for example
  `claude --allowedTools "mcp__ktest-lab__*" --disallowedTools "Bash,Read,Edit,Write,WebFetch,WebSearch"`.
  An agent with a shell can go around the server.
- Keep the SSH key and the kubeconfig of the server where the agent cannot read them.
- Read-only is not secret-free. Logs, journals and ConfigMaps can contain passwords or tokens, and
  the agent can read them.

To give an agent fewer tools, list them in its client, for example in `permissions.allow` of the
`.claude/settings.json` of the agent.

## Try it with an agent

Add the server to Claude Code:

```sh
claude mcp add ktest-lab -- ktest-mcp --inventory /path/to/hosts.yaml
```

From a checkout of ktest-mcp, without an install:

```sh
claude mcp add ktest-lab -- uv run --directory /path/to/ktest-mcp ktest-mcp --inventory /path/to/hosts.yaml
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
- "Read the Secret of the ServiceAccount default." The agent must report that it cannot.

## Development

```sh
make test    # ty, pylint, ruff format, and the unit tests with coverage
make fmt     # format with ruff format
```

ktest-mcp gets ktest-api from git (the branch main). To use a new ktest-api main:

```sh
UV_NO_GITHUB_FAST_PATH=1 uv lock --upgrade-package ktest-api --refresh-package ktest-api
```
