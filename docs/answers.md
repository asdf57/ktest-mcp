# Answers and pages

This document tells the form of the answer of each tool.
It also tells how the server sends a large answer in pages.

## The result contract

The answer of each tool has one of three forms:

- `null`: "not there". For example: a file, a chain, a build, a pod log that does not exist.
- A small object. For example: `node_facts`, `node_resources`, `k8s_get`, `pod_probe`.
- An object with exactly one of `items` (a list) or `text` (a string).

Beside `items` or `text`, an object can have context fields:

- A context field is a string, a number, a bool or `null`. It is never a list or an object.
- Each page repeats the context fields.
- A context field never has the name of a header field.
  The one exception is `truncated`: the tool gives it, and a page has it in the header.

A narrowing argument that matches nothing gives `{"items": []}`, not `null`.
An argument that names a thing that does not exist gives `null`.
An example is `interface` of `node_neighbors` for an interface that the node does not have.

An empty value (`""`, or `[]` for `units`) is an error. It does not mean "all".
A value that is not in a fixed set (for example `state`) is an error, not `{"items": []}`.

A test calls each tool through the server and checks this contract.

## The answer of each tool

| Tool | Answer |
|------|--------|
| `nodes`, `node_processes`, `node_packages`, `node_journal_boots`, `node_filesystems`, `node_certificates` | `{items}` |
| `node_apt_history` | `{items: [{start, end, commandline, requested_by, error, changes}]}`, newest first; the times are the local time of the node |
| `node_containers`, `node_interfaces`, `node_sockets`, `node_routes`, `node_route_rules` | `{items}` |
| `node_neighbors` | `{items}`, or `null` if the node has no interface with the name `interface` |
| `node_devices`, `node_units`, `node_sandboxes`, `node_images`, `node_modules` | `{items}` |
| `node_sysctls` | `{items: [{name, value}]}`; `value` is `null` if the kernel has no such sysctl |
| `node_unit` | the unit, or `null` if systemd has no such unit |
| `node_conntrack` | the table, or `null` if the module `nf_conntrack` is not loaded |
| `k8s_service_endpoints` | `{namespace, name, type, cluster_ip, ports, selector, items: endpoints}`, or `null` if the Service does not exist |
| `k8s_top_nodes` | `{truncated, items: [{node, cpu_cores, memory_bytes, cpu_percent, memory_percent}]}`; a node whose kubelet does not answer has `error` |
| `k8s_top_pods` | `{truncated, failed_nodes, items: [{node, namespace, name, cpu_cores, memory_bytes, containers}]}`, busiest first |
| `node_journal`, `node_kernel_problems` | `{tail, items}`, or `null` if the boot is not in the journal |
| `node_iptables_chains` | `{table, items: [{chain, rule_count}]}` |
| `node_iptables` | `{table, chain, items: rules}`, or `null` if the table has no such chain |
| `node_fdb` | `{items}`, or `null` if the node has no such interface |
| `node_nftables_chains` | `{items: [{family, table, chain, type, hook, priority, policy, rule_count}]}` |
| `node_nftables` | `{family, table, chain, items: [{handle, expr, packets, bytes, comment}]}`, or `null` if there is no such chain |
| `node_link_stats` | `{interface, driver_counters, items: [{source, name, value}]}`, or `null` if the node has no such interface |
| `k8s_kubelet_config` | the configuration, or `null` if the node is not in the API |
| `k8s_health` | `{ready, live, items: [{endpoint, name, ok, reason}]}` |
| `ci_builds` | `{truncated, items: [{id, name, status, start_time, end_time, team, pipeline, job}]}`, newest first, or `null` if the job does not exist |
| `node_file`, `node_file_sudo` | `{truncated, text}`, or `null` if the file does not exist |
| `node_container_logs`, `k8s_logs` | `{tail, truncated, text}`, or `null` if the container or the pod does not exist, or (`previous=true`) if the container has no earlier run |
| `ci_build_log` | `{tail, truncated, text}`, or `null` if the build does not exist |
| `k8s_list`, `k8s_events`, `k8s_nodes`, `k8s_pods` | `{truncated, items}` |
| `k8s_workloads` | `{truncated, items: [{kind, namespace, name, desired, ready, updated, available, rolled_out, node_selector}]}` |
| `node_link`, `k8s_get` | the object, or `null` |
| `node_resources`, `node_facts`, `pod_probe`, `pod_path`, `pod_dns` | the object |
| `node_kernel_cmdline` | `{params, params_all}`; a flag has the value `null` |
| `result_page` | one page of another answer |

`tail` is the tail that the tool applied: the argument, or the bound of the profile.

For `truncated`, see [A cut answer](hardening.md#a-cut-answer).

## Pages

Each reply is one JSON text block. It has no second copy as structured content.

- An answer of at most `page_bytes` (20000 UTF-8 bytes) goes as it is, with no header.
- A larger answer goes in pages.
  The server keeps a snapshot of the answer and sends one page.
- `result_page(cursor, page)` gives any other page of the snapshot, in any order.

### The header

A page has the header, then the context fields, then one slice of `items` or `text`:

| Header field | Meaning |
|--------------|---------|
| `count` | the items of the whole answer, or the lines of its text |
| `page` | the number of this page, from 1 |
| `pages` | the count of pages |
| `cursor` | the snapshot, for `result_page` |
| `truncated` | `true` if the source has more data than the answer. The pages do not set it: `false` with more than one page is the full answer |
| `hint` | what to do next |
| `fetched_at` | the time of the snapshot (Unix seconds) |

### How the server cuts an answer

The server cuts only `items` or `text`:

- A page holds at least one item.
- A text page ends at a line end. A line that is longer than a page is cut at a character.
- An item of more than `object_bytes` is an error.
- An answer without `items` or `text` (for example `k8s_get`) of more than `object_bytes` is an error.
- The error for an item names the narrowing arguments of the tool.
- The error for an answer without `items` or `text` does not name them.
  For `k8s_get`, the error is "the object is larger than the bound object_bytes".
- An answer of more than `cache_bytes` is an error. The error names the narrowing arguments of the tool.

## The newest data first

These tools start on the last page:

- `k8s_logs`, `node_container_logs`,
- `node_journal`, `node_kernel_problems`,
- `k8s_events`,
- `ci_build_log`.

For these tools:

- Their newest data is at the end of the answer.
- The pages fill from the newest end. Thus only page 1 can be partly full.

The other tools start on page 1.

`node_apt_history` gives its items newest first. Thus page 1 has the newest events.

## Hints

The hint has one or more parts:

- Most tools: "Narrow with <the narrowing arguments of the tool> first; or call result_page(cursor, page)".
- A tool without narrowing arguments: "Call result_page(cursor, page) for another page".
- `k8s_events`: "Narrow with namespace, object_name or warnings_only first; or call result_page(cursor, page)".
- `truncated` (from `limit` or `max_bytes`): "truncated: the source has more; give narrowing arguments".
- `k8s_logs`, `node_container_logs` with `truncated`: "the newest lines are missing: give a smaller tail; with
  until or match, the scan stopped before the end of the log: give a later since".
  The answer does not tell which bound cut it, so the hint tells both.
- `ci_build_log` with `truncated`: "the log is longer than the bound; these lines are not the end of the build".
- A tool with `tail`, when the answer has `tail` entries or lines: "the newest N entries; older data can exist".
  - `node_journal`, `k8s_logs`, `node_container_logs`: "use until= (a larger tail stops at the bound)".
  - `node_kernel_problems`: "use node_journal with kernel=true and until=".
  - `ci_build_log`: "use start=".
  - The default `tail` is the bound. Thus a larger `tail` gives no more data.

The docstring of each tool with narrowing arguments names them in a line "Narrow with: ...".

## The cursor

- A cursor is random. It lives only in the server process.
- The cache holds at most `cache_bytes` of pages. A new snapshot pushes out the oldest snapshots.
- An unknown cursor (pushed out, or from another process) gives the error "call the tool again".
  This is the one "not there" that is an error, not `null`.
- A page number out of the range gives an error.
