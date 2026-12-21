# Profiles

This document tells what a profile holds: the tools, the limits, the bounds and the rate limit.
It also gives the allowed file paths, the certificate paths and the search in a log.

## What a profile is

A profile holds each setting that decides what an agent may touch, and how much.

- The server selects one profile at start (`--profile`).
- The profile stays the same while the server runs.
- To add or change a profile, edit `src/ktest_mcp/profiles.py`.
- Each entry of `PROFILES` gives each setting, each field of `Limits` and each field of `Bounds`.
- The classes `Profile` and `Bounds` have no defaults.

A profile has these settings:

| Setting | What it holds |
|---------|---------------|
| `tools` | The tool classes. ktest-mcp decides which methods of ktest-api an agent can reach. |
| `limits` | A `ktest_api.Limits`. ktest-mcp holds the values. ktest-api enforces them. |
| `bounds` | A `Bounds`: the most data of one answer of a tool (see [The bounds](#the-bounds)). ktest-mcp holds and applies them. |
| `filters` | The filters of each answer, in order (see [The filters](#the-filters)). `()`: the answers are as ktest-api gives them. |
| `rate_limit` | The most calls of each tool in each minute (a sliding window of 60 seconds). `None` is no limit. |

A call that `limits` refuses raises `ktest_api.Refused`.
Then nothing goes to the node or to the API.

To add a profile, see [Add a profile](development.md#add-a-profile).

## The profiles

There are three profiles:

- `read`: the read tools. They change nothing.
- `diagnose`: the read tools and the probe tools.
  - A probe sends test packets between two pods, or one DNS query from a pod.
  - A probe changes no state.
- `privileged-read`: the read tools and `node_file_sudo`.
  See [The profile privileged-read](#the-profile-privileged-read).

`read` and `diagnose` have the same limits and the same bounds:

| Setting | `read` | `diagnose` |
|---------|--------|------------|
| `tools` | the read tools (`ReadTools`) | the read tools and the probe tools (`ReadTools`, `ProbeTools`) |
| `limits.read_only` | `True` | `True` |
| `limits.kinds` | the kinds of `k8s_get` and `k8s_list` (no Secret) | the same |
| `limits.allowed_file_paths` | see [The allowed file paths](#the-allowed-file-paths) | the same |
| `limits.allowed_certificate_paths` | the certificates of kubeadm and of the kubelet (see [The certificate paths](#the-certificate-paths)) | the same |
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
| `filters` | `k8s.managed_fields`, `k8s.secrets`, `files.secrets` | the same |
| `rate_limit` | 60 | 60 |

### Read-only

- With `read_only`, each write action of ktest-api raises `Refused` before anything goes out.
- The Kubernetes client also refuses each request that is not a GET.
- It also refuses a GET of `exec`, `attach`, `portforward` and `proxy`.

The client allows two proxy requests of the kubelet of a node:

- the stats summary (`k8s_top_nodes`, `k8s_top_pods`);
- the configz (`k8s_kubelet_config`).

## The profile `privileged-read`

- `privileged-read` has the read tools and `node_file_sudo` (`PrivilegedReadTools`).
- `node_file_sudo` reads a file as root, through sudo.
- `filters` has only `k8s.managed_fields`: the answers hold the secret values and the key material.
- Give this profile only to an agent that may read the keys of the cluster.

Its other settings are the same as in `read`:

- `limits.read_only`, `limits.kinds`, `limits.allowed_certificate_paths` and `limits.max_seconds`,
- each field of `bounds`,
- `rate_limit`.

Its `limits.allowed_file_paths` has [the allowed file paths](#the-allowed-file-paths), and these patterns:

```
/etc/kubernetes/manifests/*.yaml
/etc/kubernetes/*.conf
/etc/kubernetes/pki/*
/var/lib/kubelet/pki/*
```

- `*` also matches `/`. Thus `/etc/kubernetes/pki/*` allows `/etc/kubernetes/pki/etcd/ca.key`.
- `/var/log/*` of the read list also matches the container logs (`/var/log/pods/*`).
  In each profile, the SSH user cannot read `/var/log/pods` (mode 750, root).
  `node_file_sudo` reads them as root.
- `node_file` of this profile also reads these paths, as the SSH user.

No profile allows these paths:

- `/var/lib/kubelet/pods/*`: the mounted volumes, also the content of Secrets,
- `/etc/shadow`,
- `/etc/sudoers` and `/etc/sudoers.d/*`.

## The filters

The field `filters` of a profile holds the filters of each answer, in order.
A filter removes data from an answer before the agent gets it.
The code is in `src/ktest_mcp/filters/`.

Each filter has a kind: the data that it changes.

- `k8s_object`: a Kubernetes object.
  `k8s_get`, `k8s_list`, and `raw` of `include_raw` (`k8s_events`, `k8s_nodes`, `k8s_pods`).
- `file`: the content of a file. `node_file` and `node_file_sudo`.

The filters:

| Filter | Kind | `read` | `diagnose` | `privileged-read` |
|--------|------|--------|------------|-------------------|
| `k8s.managed_fields` (`k8s.FILTER_MANAGED_FIELDS`) | `k8s_object` | yes | yes | yes |
| `k8s.secrets` (`k8s.FILTER_SECRETS`) | `k8s_object` | yes | yes | no |
| `files.secrets` (`files.FILTER_SECRETS`) | `file` | yes | yes | no |

`k8s.managed_fields` removes `metadata.managedFields`. It is noise, not a secret.

`k8s.secrets` removes the values in [Removed values](hardening.md#removed-values).

`files.secrets` removes the key material of a file:

- A kubeconfig (a path that matches `/etc/kubernetes/*.conf`):
  the value of each `client-key-data` and `token` under `users[].user` becomes `<removed>`.
  The rest stays. The answer is the kubeconfig as YAML text.
- A kubeconfig that is not valid YAML, or is not a mapping, becomes `<removed>`.
- A file whose name ends with `.key` becomes `<removed>`.
- `truncated` stays as ktest-api gives it.

The profile `privileged-read` has only `k8s.managed_fields`.
Its answers hold the secret values and the key material.

`node_sandboxes` does not use the filters of the profile.
It removes the annotation `kubectl.kubernetes.io/last-applied-configuration` in each profile.

## The allowed file paths

- `node_file` reads only a path that matches one of these patterns.
- `node_sysctls` reads only a sysctl whose file under `/proc/sys` matches.
- The patterns are fnmatch patterns: `*` also matches `/`.
- `[!x]` matches one character that is not `x`.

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
/var/lib/kubelet/config.yaml
/var/lib/kubelet/kubeadm-flags.env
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

### Real paths

Some entries are the real paths of other entries:

- `/usr/lib/os-release` is the real path of `/etc/os-release` on Debian.
- `/run/systemd/resolve/*` holds the real path of `/etc/resolv.conf` with systemd-resolved.
- `/sys/devices/virtual/net/*` holds the real path of a virtual interface (veth, bridge, vxlan).
- `/sys/devices/pci*/net/*` holds the real path of a physical interface.
  The PCI files of the device (`config`, `rom`) are not under `net/`.

### Sysctls that the patterns leave out

The sysctl patterns leave out two files:

- `net/ipv4/tcp_fastopen_key` holds a key. An SSH user root can read it.
- `fs/binfmt_misc` is an automount. A read mounts it.
  In `/proc/sys/fs`, only `binfmt_misc` starts with `b`.

## The certificate paths

`limits.allowed_certificate_paths` holds these paths.
ktest-api enforces them in `node.certificate()`.

- `node_certificates` reads each exact path of the list, with sudo.
- It leaves out a path that does not exist on the node.
- It does not read a pattern (with `*`, `?` or `[`).
- A pattern only allows a real path.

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

## The limits

`Limits` of ktest-api has one limit of time:

- `max_seconds`: the longest time of each node command and each Kubernetes request.

`Limits` has no size limit. The sizes are in `Bounds`.

## The bounds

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

### The bound of each tool

The column "Narrow with" is the line "Narrow with:" of the tool description. The hints of the pages use it.

| Tool | Size argument | Bound (`Bounds`) | Narrow with |
|------|---------------|------------------|-------------|
| `node_journal` | `tail` | `journal_entries` | `units`, `match`, `boot`, `since`, `until`, `priority`, `kernel`, `tail` |
| `node_kernel_problems` | `tail` | `journal_entries` | `boot`, `tail` |
| `node_file` | - | `file_bytes` | - |
| `node_resources` | - | `file_bytes` (each file) | - |
| `node_container_logs` | `tail` | `log_lines`, `log_bytes`; `log_scan_bytes` and `log_context` for a search | `tail`, `since`, `until`, `match`, `context` |
| `node_containers` | - | - | `state`, `pod`, `name` |
| `node_sandboxes` | - | - | `namespace`, `state` |
| `node_images` | - | - | `name` |
| `node_modules` | - | - | `name` |
| `node_sysctls` | - | `sysctl_names` (the count of names) | - |
| `k8s_list` | `limit` | `list_items` | `namespace`, `label_selector`, `field_selector`, `limit` |
| `k8s_events` | `limit` | `list_items` | `namespace`, `object_name`, `warnings_only`, `limit` |
| `k8s_nodes` | `limit` | `list_items` | `limit` |
| `k8s_pods` | `limit` | `list_items` | `namespace`, `label_selector`, `node`, `limit` |
| `k8s_workloads` | `limit` | `list_items` | `kind`, `namespace`, `limit` |
| `k8s_top_nodes` | - | `list_items` (the nodes) | - |
| `k8s_top_pods` | `limit` (after the sort) | `list_items` (the nodes, and the pods) | `node`, `namespace`, `limit` |
| `k8s_logs` | `tail` | `log_lines`, `log_bytes`; `log_scan_bytes` and `log_context` for a search | `tail`, `since`, `until`, `match`, `context` |
| `ci_build_log` | `tail` | `log_lines`, and `ci_log_bytes` for the bytes that it reads | `tail`, `start`, `match` |
| `ci_builds` | `limit` | `list_items` | `limit` |
| `node_link_stats` | - | - | `match` |
| `node_nftables_chains` | - | - | `family` |

The other tools give small answers. They have no size argument.

### Other arguments that select a part

- `interface` (`node_neighbors`, `node_fdb`, `node_link`, `node_link_stats`): only the entries of that interface.
  If the node has no such interface, the answer is `null`.
- `pattern` (`node_packages`) and `name` (`node_processes`): only the matching rows.
- `package` and `since` (`node_apt_history`):
  - `package`: only the events that change the package.
  - `since`: only the events that start at that local time of the node or later.
- `sort` (`k8s_top_pods`): `"cpu"` (the default) or `"memory"`. Another value is an error.
- `state` (`node_containers`): `created`, `running`, `exited` or `unknown`. Another value is an error.
- `state` (`node_sandboxes`): `ready` or `notready`. Another value is an error.
- `start` (`ci_build_log`): `tail` lines from the line `start`, not the last lines.

### Free-text arguments

`text_arg_chars` bounds each free-text argument:

- `match` of `node_journal`, `k8s_logs`, `node_container_logs`, `ci_build_log` and `node_link_stats`,
- `name` of `node_processes`, `node_images` and `node_modules`,
- `pod` and `name` of `node_containers`,
- `interface` of `node_link`, `node_link_stats` and `node_neighbors`,
- `chain` of `node_iptables`, `table` and `chain` of `node_nftables`,
- `namespace` of `k8s_top_pods`.

A longer value is an error.
A free-text argument with a NUL character is also an error.

### An empty value

An empty value is an error. It never means "all".

- An empty text (`""`) is an error, in each tool.
- `units: []` of `node_journal` is an error.
- To get all, leave out the narrowing argument.

`units` of `node_journal` takes exact unit names. A glob (`*`, `?`, `[`) is an error.

## A search in a log

`k8s_logs` and `node_container_logs` have the same search arguments.
Each line of the answer starts with its time (RFC 3339, UTC, to the microsecond).

- `since` and `until`: RFC 3339 times with a zone, for example `2026-12-20T10:00:00Z`.
  - The tool compares the times to the microsecond.
  - A time without a zone is an error.
- `match`: only the lines that contain this text (plain text, case-sensitive).
- `context`: with `match`, also this many lines before and after each match (0 to `log_context`).
  - Without `match`, `context` is an error.
  - Groups that overlap or touch become one group.
  - A line `--` separates two groups.

### Without a scan

Without `until` and `match`, the source gets `tail`, `since` and `log_bytes`.

### With a scan

With `until` or `match`, the tool scans:

- The source sends at most `log_scan_bytes` from `since` on. It gets no `tail`.
- Without `since`, the scan starts at the start of the log. Thus a large log can hide its newest matches.
- The tool selects the lines by `since` and `until`. `until` never stops the read.
- The tool keeps the newest `tail` lines (with `match`: the newest `tail` matches).
- The tool cuts the text to `log_bytes` and keeps its start, as `ci_build_log` does.

`truncated` is `true` if `log_scan_bytes` or `log_bytes` cut the log.

## The rate limit

Each tool takes at most `rate_limit` calls in each minute (a sliding window of 60 seconds).

- Each profile has 60: one call each second on average, for one agent.
- Each tool has its own count. `result_page` is a tool, so it also has its own count.
- There is no command line option for it.
- To change it, give `rate_limit` a number (or `None`: no limit) in `profiles.py`.

A call over the rate limit gets the error "rate limit: N calls per minute".
