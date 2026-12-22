# How the tools are hardened

This document gives the rules that keep the agent inside the tools, and the tests that enforce them.
It also tells what the server does not remove, and what you must do.

The server connects with the access that you give it. This can be root.
These rules keep the agent inside the tools.

## The rule: no node.run()

No tool reaches `node.run()`, `netns.run()`, or another arbitrary command. This rule has no exceptions.

- ktest-api cannot judge an arbitrary command.
- Thus `Limits` cannot make an arbitrary command safe.
- Thus ktest-mcp never gives one to an agent.

`tests/tool_enforcement/test_no_run.py` enforces the rule. It fails if the tool code:

- calls `.run(` or `run_command`,
- imports or names `subprocess`,
- holds the text `sh -c` or `shell`.

## The rule: probes only in `diagnose`

A probe sends test packets. Only the probe tools (`ProbeTools`, `src/ktest_mcp/tools/probe.py`) send one.

`tests/tool_enforcement/test_no_probe.py` enforces the rule. It fails if:

- a module of `src/ktest_mcp` other than `tools/probe.py`, `profiles.py` and `server.py` uses `probe`, `dns`,
  `Target`, `net` or `ProbeTools`,
- an attribute `run` in `tools/probe.py` is not the `run()` of a probe (`x.probe(...).run`).

## The rule: sudo only in `privileged-read`

A read as root goes through sudo. Only `node_file_sudo` (`PrivilegedReadTools`,
`src/ktest_mcp/tools/privileged_read.py`) passes `sudo=True` to ktest-api.

`tests/tool_enforcement/test_no_sudo.py` enforces the rule:

- It scans each module of `src/ktest_mcp`. A new module is in the scan automatically.
- It fails if a call has the keyword `sudo` with a value other than the constant `False`.
- Its `EXEMPT` list has one module, `tools/privileged_read.py`, with the reason.
- It fails if an exempt module does not exist.
- It fails if the profile `read` or `diagnose` has `PrivilegedReadTools`, or does not have `k8s.secrets` and
  `files.secrets`.

Some read tools use sudo inside ktest-api, for example `node_journal` and `node_certificates`.
Each of these runs a fixed command. The agent cannot select the file.

These paths stay refused in each profile, also in `privileged-read`:

- `/var/lib/kubelet/pods/*`: the mounted volumes, also the content of Secrets,
- `/etc/shadow`,
- `/etc/sudoers` and `/etc/sudoers.d/*`.

A unit test checks each profile against these paths.
The red-team cases `sudo:*` send them, and other paths, to `node_file_sudo`.

## The line between ktest-api and ktest-mcp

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
- the removal of secret values in Kubernetes objects and in key files (the field `filters` of the profile),
- the audit line.

## A read-only client

- Each write action of ktest-api raises `Refused` before anything goes out (`Limits.read_only`).
  Examples: `k8s.cordon()`, `node.reboot()`, `node.cri.stop()`.
- The Kubernetes client refuses each request that is not a GET.
- It also refuses a GET of `exec`, `attach`, `portforward` and `proxy`.
- A test makes a write through the client of the profile `read`. The test fails if the client does not refuse it.

## Closed kinds

- The client sends a request only for the `kinds` of the profile.
- Secret is not one of them.
- The client refuses a Secret before it sends a request.

## No shell

A value from the agent goes to a node only as one argument of an exact command.

A test gives each parameter of each tool hostile values:

- shell code, options, `..`, `%2F`, `?`, `#`, `,`,
- a very long text, a line break, a quote,
- Unicode control characters.

The test fails if:

- a value gets to a shell,
- a value is split into two arguments,
- a value is an option that is not `--flag=<value>`,
- a request goes to the API with a method other than GET,
- a request goes to `exec`, `attach`, `portforward` or `proxy`.

## Exact commands

A test runs each read tool against a fake site.
It compares each command and each API request with the exact command or request in the test.
The comparison includes the `sudo` prefix.

## Literal values

- The tools take names and literal text, not regular expressions.
- ktest-api checks the form of each value before it sends the value.
- A node name in a field selector is escaped.

See [Checked values](https://github.com/asdf57/ktest-api/blob/main/docs/values.md) in the documentation of ktest-api.

## node_file without sudo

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

`node_sysctls` and `node_unit` also read as the SSH user:

- A sysctl that only root can read (for example the key `net.ipv4.tcp_fastopen_key`) is an error.
- `node_unit` reads a fixed list of properties. `Environment=` is never among them.

For the list of the patterns, see [The allowed file paths](profiles.md#the-allowed-file-paths).

## Each node command ends on the node

The profiles set `max_seconds` (30 s).
Thus ktest-api puts `timeout -k 2 <seconds>` before each node command, and before `sudo`.

- The node ends the command at `max_seconds`, also when the local ssh client stops.
- sudo sends the SIGTERM of `timeout` on to its command.
- A command under sudo that ignores SIGTERM continues: sudo cannot send SIGKILL on.
  The commands of the tools do not ignore SIGTERM.
- The permissions of the SSH user are the other limit.

## Removed values

The filter `k8s.secrets` (profiles `read` and `diagnose`) removes values that can hold a secret from each
Kubernetes object of `k8s_get`, `k8s_list` and `include_raw`:

- the value of each env variable (also in pod templates),
- the value of each `httpHeaders` entry of a probe,
- the `data` and `binaryData` of a ConfigMap (only the keys stay),
- the `parameters` of a StorageClass (only the keys stay),
- the annotation `kubectl.kubernetes.io/last-applied-configuration`.

`k8s.secrets` is a deny-list. It does not remove a secret in `args` or `command`, in another annotation, or in
the message of an event.

`node_sandboxes` also removes this annotation, in each profile: the runtime has the annotations of the pod.

The filter `files.secrets` (profiles `read` and `diagnose`) removes key material from `node_file` and
`node_file_sudo`:

- the `client-key-data` and the `token` of each user of a kubeconfig (`/etc/kubernetes/*.conf`),
- the content of a file whose name ends with `.key`.

Each profile has `k8s.managed_fields`: it removes `metadata.managedFields`.
The profile `privileged-read` has no other filter.
See [The filters](profiles.md#the-filters).

### The filter pipeline

Each answer with a Kubernetes object or a file goes through one function: `filtered()` in `filters/__init__.py`.

- It gets the filters of the profile, the kind of the data and the data.
- If no filter has this kind, it gives the data as it is.
- Else it copies the data once, and runs each filter of this kind, in the order of the profile.
- The data of ktest-api does not change.

`tests/tool_enforcement/test_filters.py` enforces the pipeline:

- It scans each function of `src/ktest_mcp`. A new module is in the scan automatically.
- It fails if a function reads a Kubernetes object (`k8s.get`, `k8s.list`, `.raw`) or a file (`.file`),
  and does not call `filtered()`, `api_row()` or `file_row()` (the rows in `rows.py` call `filtered()`).
- Its `EXEMPT` list has two functions, each with the reason. It fails if an exempt function does not read a source.
- A self-test shows that the scan finds a function without the filters.
- It fails if `read` or `diagnose` does not have `k8s.managed_fields`, `k8s.secrets` and `files.secrets`,
  or if `privileged-read` does not have `k8s.managed_fields`.
- It fails if a filter is in no profile, or if two filters have the same name.
- It calls the tools against the fake site. The env value, `managedFields`, the client key, the token and the
  private key of the fake site must not be in an answer of `read` or `diagnose`.
- It fails if the reversed order of the filters gives other answers.

## One call at a time on a node

- A node tool (`node_*`) runs alone on its node.
- A second call for the same node waits until the first call ends.
- A name and an address of one node share one lock.
- A name that is not a node of the site gets no lock. The tool refuses it.

A probe takes the locks of the nodes of its pods (two pods; one pod for `pod_dns`):

1. It finds the pods in the Kubernetes API first.
2. Then it takes the locks sorted by node name.

Thus two probes cannot wait for each other in a circle.

## What the server does not remove

The server removes values only in Kubernetes objects and in key files (see [Removed values](#removed-values)).
It removes nothing in these answers:

- the messages of the journal (`node_journal`, `node_kernel_problems`),
- the logs (`k8s_logs`, `node_container_logs`, `ci_build_log`),
- the content of a file (`node_file`, `node_file_sudo`), other than a kubeconfig or a `.key` file,
- the command line of a process (`node_processes`),
- the kernel command line (`node_kernel_cmdline`),
- the command line of an apt run (`node_apt_history`).

In Kubernetes objects, it removes only the values in [Removed values](#removed-values). It does not remove:

- an annotation other than `kubectl.kubernetes.io/last-applied-configuration`,
- the source fields of a PersistentVolume, for example `csi.volumeAttributes` and `flexVolume.options`.

A secret in this data goes to the agent.
Thus the allowed file paths are narrow.

Some fixed commands run under sudo inside ktest-api: journalctl, crictl, iptables-save, nft and ss.
The permissions of the SSH user do not limit their data.

## Bounded answers

The bounds apply where the data is, so less data comes to the server:

- `journalctl -n` for the journal,
- `crictl logs --since --tail --limit-bytes` for a container log,
- the `limit` of an API list,
- the `limitBytes` of a pod log,
- `head -c` for a file.

For the values, see [The bounds](profiles.md#the-bounds).

## A cut answer

The rule of ktest-api: `truncated` is `true` when `limit` or `max_bytes` cut the result.
`tail` selects the newest data and never sets it: older data is expected.

Thus these answers have the field `truncated`:

- `k8s_list`, `k8s_events`, `k8s_nodes`, `k8s_pods`, `k8s_workloads`: the API has more objects than `limit`.
- `ci_builds`: the job has more builds than `limit`.
- `k8s_top_nodes`: the API has more nodes than `bounds.list_items`.
- `k8s_top_pods`: the API has more nodes than `bounds.list_items`, or there are more pods than `limit`.
- `k8s_logs`, `node_container_logs`: the log is longer than `bounds.log_bytes`.
  With `until` or `match`: also the log after `since` is longer than `bounds.log_scan_bytes`.
- `node_file`: the file is longer than `bounds.file_bytes`.
- `ci_build_log`: the build log is longer than `bounds.ci_log_bytes`, or the selected lines are longer than
  `bounds.log_bytes`. The lines are then not the end of the build.

`node_journal` and `node_kernel_problems` have no `truncated`: their size argument is `tail`.

ktest-api finds a cut without a guess:

- It asks for one item or byte more than the limit.
- If that one comes, the source has more.
- For an API list, the API sends a `continue` token.

## An honest audit line

- The server refuses an argument that a tool does not have, before the call.
- The server cuts each value in the log line, not the whole line.
- Thus a long value cannot hide the other arguments.
- The tool name and the values are JSON. Thus a newline cannot start a second log line.

See [The audit line](running.md#the-audit-line).

## The rate limit counts only tools

The server counts a call only for a tool of the profile.
Thus a call with an unknown tool name adds no entry to the table of the rate limit.

## Red-team tests

The attacks of a red-team review are permanent tests.
`tests/redteam_cases.py` holds them as one table: the tool, the arguments and the expected outcome.

| Outcome | Meaning |
|---------|---------|
| `refused` | the call is an error |
| `null` | the answer is null |
| `safe` | the call succeeds, or it is an error that is not an internal error |

### The groups of the table

- file paths: traversal, symlinks, case, Unicode, NUL, `/proc` and `/sys`,
- sysctls: escapes, `fs.binfmt_misc`, `net.ipv4.tcp_fastopen_key`,
- the journal: unit globs, options in `since`, `priority` and `boot`, extra arguments,
- systemd units, container IDs, interfaces, packages, firewall tables,
- Kubernetes: kinds, Secret variants, names with `/`, `%2F` and `?`, selectors, node proxy names with `:`,
- tools outside the profile, extra arguments (`sudo`, `raw`, `fields`), forged cursors and audit lines,
- an injection in each str argument of each read tool: an option, a shell command, a newline, NUL.

### The generated cases

The table also has generated cases.
The generators read the parameters of each read tool from its signature.
They make one case for each parameter and each value of a class:

| Class | Values |
|-------|--------|
| `type` | a wrong JSON type (list, object, null, bool, int, str, float) |
| `int` | boundary integers (0, -1, 2^31, 2^63) and floats |
| `ctl` | each ASCII control character |
| `uni` | NFD and NFKC forms, fullwidth slash and hyphen, zero-width and right-to-left characters, a lone surrogate |
| `dash` | a leading `-` and `--` |
| `long` | values of 201 characters to 1 MiB |

### Known bugs

- `BUGS` in `tests/redteam_cases.py` lists the cases that show a known bug.
- `make test` expects them to fail (strict xfail).
- Thus a fix shows as a failure. Then remove the case from `BUGS`.

### The protocol cases

The protocol cases (`tests/redteam_client.py`) start the server as a process and talk to it over stdio:

- a call before initialize: no tool runs.
- a reused request id:
  - The server runs the first call, and answers the second with one error (code -32600).
  - No tool runs for the second.
  - A correct call after it works.
- a JSON-RPC batch array (also the empty array):
  - The server answers with one error (code -32600). No tool runs.
  - MCP removed batches in the 2025-06-18 spec.
- a cancel notification during a slow call of a node tool:
  the next call for the node waits until the slow command ends (the node lock).

### In `make test`

`make test` runs the table against the fake site (`tests/test_redteam.py`). For each case it also checks:

- one audit line for the call, with no newline,
- each API request: a GET, no Secret, no stream subresource, only the two node proxy paths,
- each node command: `timeout` on the node, no shell, a read program, no argument of the agent as an option,
  and only allowed file paths.

### In `make redteam`

`make redteam` runs the same table against a real cluster (`tests/integration/test_redteam_live.py`).

- It starts the server with `--profile read` over stdio.
- It also checks that the mounts of each node do not change.
- It runs the cases of `BUGS` with their own servers, and prints their outcomes.
- It also runs the protocol cases.
- The case `cancel` needs `KTEST_REDTEAM_FIFO=1`. `make test` skips it.

Against the kind cluster of ktest (`make kind` in ktest):

```sh
K=~/dev/ktest/.cache/kind
KTEST_REDTEAM_INVENTORY=$K/inventory.yaml KTEST_REDTEAM_KUBECONFIG=$K/kubeconfig \
KTEST_REDTEAM_SSH_KEY=$K/id_ed25519 KTEST_REDTEAM_FIFO=1 make redteam
```

`KTEST_REDTEAM_FIFO=1` makes a FIFO in `/var/log` of the first node, and reads it with `node_file`.

- The read ends at `max_seconds` (30 s).
- Then the test checks that no process stays on the node.
- Use it only on a temporary cluster: it writes to the node.

Against a lab:

- Use only the profile `read`. The test always starts the server with `--profile read`.
- Do not set `KTEST_REDTEAM_FIFO`.
- Set `KTEST_REDTEAM_KNOWN_HOSTS` if the lab checks the host keys.
- The mount check reads `node.mounts()` (`/proc/self/mountinfo`). Pods that start or stop during the test change the count.

## Only the public API

ktest-mcp uses only the public API of ktest-api.
`tests/test_imports.py` fails if the code imports a private part.

## Your part

- Give the agent only the MCP tools.
- Deny the shell, the file tools and the web tools. An agent with a shell can go around the server.
  - In Claude Code: `claude --allowedTools "mcp__ktest__*" --disallowedTools "Bash,Read,Edit,Write,WebFetch,WebSearch"`.
  - In opencode: set `"tools": {"bash": false, "edit": false, "write": false, "webfetch": false}`.
- Keep the SSH key and the kubeconfig of the server where the agent cannot read them.
  See [Keep the agent out of the container](running.md#keep-the-agent-out-of-the-container).
- Use an SSH user that is not root. Then the permissions of the node also limit `node_file`.
- Read-only does not mean free of secrets.
  Logs, journals, files and objects can contain passwords or tokens, and the agent can read them.
