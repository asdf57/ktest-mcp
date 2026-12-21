# The tools

This document lists the tools of ktest-mcp and what each tool gives.
For the form of each answer, see [Answers and pages](answers.md).

## The tools of each profile

- The profile `read` has the read tools. They read data and change nothing.
- The profile `diagnose` has the read tools and the probe tools.
- The profile `privileged-read` has the read tools and `node_file_sudo`.

See [Profiles](profiles.md).

## On a node

### Start

- `nodes`: the nodes of the site. Start here.

### The journal

- `node_journal`: the journal and the kernel log, by unit, time range, match (a text) or priority.
- `node_kernel_problems`: the common kernel problems (hung tasks, OOM kills, Oops, lockups, I/O errors).
- `node_journal_boots`: the boots in the journal.

### The system

- `node_resources`: the memory, the load and the pressure.
- `node_filesystems`: the filesystems and their use.
- `node_certificates`: the Kubernetes certificates and their end dates.
- `node_file`: a file in the allowed file paths.
- `node_file_sudo` (profile `privileged-read`): a file in the allowed file paths, read as root.
  See [A file as root](#a-file-as-root-profile-privileged-read).
- `node_processes`: the processes and their states.
- `node_packages`: the dpkg packages.
- `node_apt_history`: the apt runs: what apt installed, upgraded or removed, when, and by which user.
- `node_units`: the systemd units and their start order.
- `node_unit`: the state of one systemd unit.
  It gives: active or not, the result, the restarts, the main pid and its exit.
- `node_facts`: the hostname, the OS, the kernel, the CPUs, the memory and the uptime.
  It also gives the sync and the offset of the clock.
- `node_kernel_cmdline`: the parameters of the kernel command line (`/proc/cmdline`).
- `node_modules`: the loaded kernel modules.
- `node_sysctls`: the values of some sysctls, for example `net.ipv4.ip_forward`.

### The network

- `node_devices`: the NICs: the devices behind the interfaces, their drivers and their firmware (ethtool -i).
- `node_interfaces`: the network interfaces.
- `node_link`: one network interface, with its VXLAN settings.
  The settings are the VNI, the port, the local address and the underlay device.
- `node_routes`: the IPv4 routes of the main table.
- `node_route_rules`: the routing policy rules (ip rule).
- `node_sockets`: the listening TCP and UDP sockets, with their processes.
- `node_neighbors`: the neighbor table (ARP and NDP). With `interface`, `null` if the node has no such interface.
- `node_fdb`: the FDB of a bridge or a vxlan interface. For Flannel: the remote node of each VTEP MAC.
- `node_link_stats`: the counters of one interface.
  The counters come from the kernel (`ip -s -s link`) and from the driver (`ethtool -S`).
- `node_conntrack`: the connection tracking table: the count, the most entries, and the drop counters of the kernel.

### The firewall

- `node_iptables_chains`: the iptables chains of a table, and the number of rules of each chain.
- `node_iptables`: the rules of one iptables chain.
- `node_nftables_chains`: the nftables chains, with the hook, the priority, the policy and the number of rules.
- `node_nftables`: the rules of one nftables chain, with their counters.

### The container runtime

- `node_containers`: the containers of the container runtime.
- `node_container_logs`: the log of a container from the container runtime (crictl).
  It works also when the API server is down.
- `node_sandboxes`: the pod sandboxes of the container runtime (crictl pods).
- `node_images`: the container images of the container runtime (crictl images).

## In the cluster

- `k8s_nodes`: the nodes and their conditions.
- `k8s_events`: the events.
- `k8s_pods`: the pods. Each pod has:
  - its owner,
  - its node selector and tolerations (where it can run),
  - why the scheduler cannot place it,
  - its containers: the state and its reason, the last exit, the requests and the limits.
- `k8s_workloads`: the Deployments, StatefulSets or DaemonSets, their rollout, and the node selector of their pods.
- `k8s_logs`: the log of a container. It can also be the log before the last restart.
- `k8s_top_nodes`: the CPU and the memory that each node uses, and their percent of the allocatable values.
- `k8s_top_pods`: the pods that use the most CPU (or the most memory, with `sort="memory"`).
- `k8s_service_endpoints`: a Service and its endpoints, with their conditions, nodes and pods.
- `k8s_kubelet_config`: the configuration that the kubelet of a node uses now (configz).
- `k8s_health`: the readyz and livez checks of the API server.
- `k8s_get`, `k8s_list`: the objects of a fixed list of kinds.
  - Without `namespace`, both use the namespace `default`.
  - `k8s_list` with `all_namespaces: true` lists all namespaces. Then do not give `namespace`.

### The top tools

`k8s_top_nodes` and `k8s_top_pods` read the stats summary of the kubelet of each node through the API server.
The cluster needs no metrics-server.

### The kinds of `k8s_get` and `k8s_list`

- Pod, Node, Namespace
- Deployment, DaemonSet, StatefulSet, ReplicaSet
- Service, Endpoints, EndpointSlice, Ingress, NetworkPolicy
- Event, ConfigMap, ServiceAccount, Lease
- Job, CronJob
- PersistentVolume, PersistentVolumeClaim, StorageClass
- CustomResourceDefinition

Secret is not in the list.

## Between two pods (profile `diagnose`)

- `pod_probe`: ICMP echo requests from one pod to another pod.
  - It gives the replies, the loss, the round trip, and the interface out.
  - With `mtu`, it also tests the path MTU.
    It sends one packet of `mtu` bytes and one of `mtu + 1` bytes, with Don't Fragment set.
- `pod_path`: the same probe, and tcpdump in the target pod.
  It gives the interface where each echo request arrives.

A probe has fixed settings:

- The two pods come from the Kubernetes API (namespace and name).
- The target is the IPv4 address of the target pod.
- An agent cannot give an address or a host name.
- The probe sends 3 echo requests, 0.2 s apart, and waits 2 s for each reply.
- `pod_path` captures only the headers (96 bytes) of the echo requests to the target pod.
  It captures at most 3 packets on each interface, for about 4 s.
- The commands run in the network namespace of each pod with nsenter, under sudo.
  They are ip, ping and tcpdump of the node.

## DNS from a pod (profile `diagnose`)

- `pod_dns`: one DNS query from a pod, with dig of its node. It answers "Does DNS work from this pod?".
- The answer has `pod`, `node`, `name`, `type`, `server`, `rcode`, `answers` and `time_ms`.
- `rcode` is the status of the reply, for example `NOERROR` or `NXDOMAIN`.
  - It is `timeout` if no server replies.
  - NXDOMAIN and a timeout are answers, not errors.

The query has fixed settings:

- The pod comes from the Kubernetes API (namespace and name).
- `type` is `A`, `AAAA`, `SRV` or `PTR`. ktest-api checks the name before the query.
- `server` is an IP address. `null` asks the first DNS server that kubelet gives the pod.
- dig waits 2 s for a reply and sends the query at most two times. The agent cannot change these values.
- The command is `dig +yaml +time=2 +tries=2 -t <type> @<server> <name>`.
  It runs in the network namespace of the pod with nsenter, under sudo.
- The node needs dig: the Debian package `bind9-dnsutils`.
  Without dig, the tool gives an error that tells this.
- The server takes the lock of the node of the pod, as for a probe.

## A file as root (profile `privileged-read`)

- `node_file_sudo`: the content of a file, read as root through sudo.
  Use it for a file that the SSH user cannot read.
  Examples: `/etc/kubernetes/manifests/kube-apiserver.yaml`, `/var/log/pods/*`.
- The path must match an allowed path of the profile.
- ktest-api checks the path and its real path (`realpath -e`, also under sudo).
- The read is `timeout -k 2 <max_seconds> sudo -n -- head -c <file_bytes + 1> -- <real path>`.
- The answer has `truncated` and `text`, as for `node_file`. A missing file gives `null`.
- The profile `privileged-read` has no file filter: the answer is the file as it is.

For the paths, see [The profile privileged-read](profiles.md#the-profile-privileged-read).

## Raw data

The answer of a tool has the fields that ktest-api reads, not the raw data.
The argument `include_raw` adds it, only on the Kubernetes tools.

- These tools take it: `k8s_events`, `k8s_nodes`, `k8s_pods`.
- With `include_raw: true`, each object of the answer has `raw`: what the API sent.
- The tool removes the values of a Kubernetes object as `k8s_get` does (env values, for example).
  The profile `privileged-read` does not remove them. It removes only `metadata.managedFields`.
- The node tools have no `include_raw`.
  Their raw data can hold a secret that no tool can find.
  Examples: the `Environment=` of a systemd unit, the field `_CMDLINE` of a journal entry.

## In CI

`ci_builds` gives the builds of a Concourse job, newest first: the status and the start and end times.
The bound of `limit` is `bounds.list_items`.

`ci_build_log` gives the log of a Concourse build, or of a rerun.

- It gives the last `tail` lines, or `tail` lines from the line `start`.
- The bound of `tail` is `bounds.log_lines` (200 in `read`).
- With `match`, it gives only the lines that contain that text.
- It reads at most `bounds.ci_log_bytes` of the log (200 MB in `read`).

The CI tools are available only if the server starts with `--concourse-url`.

- The server reads the password from `$CONCOURSE_PASSWORD`.
- Thus the agent and the process list do not see the password.

See [Concourse](running.md#concourse) for the options.
