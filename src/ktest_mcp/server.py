"""An MCP server that gives an agent read tools. It uses the public API of ktest-api.

    ktest-mcp --inventory hosts.yaml --kubeconfig kubeconfig [--profile read] [--http HOST:PORT]

Transport:
- The server talks MCP over stdio.
- With --http, it uses the streamable HTTP transport (path /mcp).

HTTP:
- --token-file gives a bearer token that each request must send.
- A host that is not loopback needs the token.
- The server refuses a request whose Host or Origin header names an unknown host.
  The known hosts are the bind host, the localhost forms and each --allowed-host.
  Thus a web page in a browser cannot call the server (DNS rebinding).

Profile:
- The server offers the tools of one profile (profiles.py).
- The Limits of the profile go to the Platform of ktest-api. ktest-api enforces them.
- In each profile, Limits.read_only refuses each write action of ktest-api. The default profile is "read".
- The profile "diagnose" also has the probes between two pods and the DNS query from a pod (ProbeTools).
- The profile "privileged-read" also has node_file_sudo (PrivilegedReadTools): it reads a file as root. It allows
  more paths, and its answers keep the secret values (profiles.py, filters/).

Give the agent only the tools of this server: no shell, no file tools, no web.

Each call of a tool writes one line to stderr: the tool, the arguments, the profile, the outcome and
the size of the answer.
"""

import argparse
import contextlib
import inspect
import json
import logging
import os
import time
from typing import Any, override

import anyio
import uvicorn
from ktest_api import Platform, SharedConnectionConfig, concourse
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.types import CallToolResult, TextContent, ToolAnnotations

from .http import http_address, http_app, loopback, read_token
from .limits import NodeLocks, RateLimit, probe_nodes
from .pages import PAGE_TOOL, Pager, Reply
from .profiles import PROFILES, Profile
from .stdio import run_stdio
from .tools import ToolContext
from .tools.probe import ProbeTools
from .utils import tool_names

INSTRUCTIONS = """Read-only tools for the nodes and the Kubernetes cluster of a site. Start with nodes.
- Services, their state and their start order: node_units (the times are seconds since the boot).
- Processes, their state and command line: node_processes.
- Logs: node_journal for systemd units, kernel=true for the kernel (dmesg), boot=-1 for the boot before;
  k8s_logs for a pod, previous=true for the container before a restart. A search in a log (k8s_logs,
  node_container_logs, node_journal): match, and since/until; context gives the lines around a match.
- First checks: k8s_nodes and k8s_events for the cluster; node_kernel_problems, node_journal_boots, node_resources,
  node_filesystems and node_certificates for a node. Times are Unix seconds unless a tool tells else.
- Network: node_interfaces, node_link (one interface, VXLAN settings), node_routes, node_route_rules, node_sockets,
  node_neighbors, node_fdb (VXLAN and bridge FDB), node_iptables_chains, then node_iptables for the rules of a chain;
  node_nftables_chains, then node_nftables for nftables. Drops and errors of an interface: node_link_stats.
  NICs, drivers and firmware: node_devices.
- The host: node_facts (OS, kernel, CPUs, memory, uptime, clock sync), node_kernel_cmdline, node_packages, and
  node_apt_history (what apt installed, upgraded or removed, and when).
- Containers without the API: node_containers, node_container_logs (the ID of node_containers), node_sandboxes,
  node_images.
- Resource use: k8s_top_nodes and k8s_top_pods (from the kubelet, no metrics-server needed).
- The API server: k8s_health (readyz and livez checks). The kubelet of a node: k8s_kubelet_config.
- Rollouts and where the pods can run: k8s_workloads (node_selector), k8s_pods (owner, node_selector, tolerations).
- A Service and its endpoints: k8s_service_endpoints.
- One systemd unit: node_unit. The kernel: node_conntrack (a full table drops packets), node_modules,
  node_sysctls (the values of sysctls; node_file also reads one).
- Probes (only in the profile diagnose): pod_probe (reachability, loss, round trip, MTU) and pod_path (the
  interface out and the interfaces where the packets arrive) between two pods. pod_dns: one DNS query from a pod.
- Objects: k8s_pods, k8s_get, k8s_list (a fixed list of kinds, no Secrets; env values and ConfigMap data are
  removed, except in the profile privileged-read). Files and sysctls: node_file (in the paths of the profile).
- A file that the SSH user cannot read (only in the profile privileged-read): node_file_sudo reads it as root.
- CI: ci_builds gives the builds of a Concourse job, ci_build_log the log of a build, if the server has a Concourse.
Answers:
- An answer is null ("not there"), a small object, or an object with items (a list) or text (a str).
- A large answer comes in pages. A page has count, page, pages, cursor, truncated, hint and fetched_at,
  and one slice of items or text. Read hint first: give narrowing arguments, or call result_page(cursor, page).
- The logs, the build log, the journal, the kernel problems and the events start on the last page: the newest
  data.
- truncated: true tells that the source has more data than the answer. The hint tells what to do. The pages
  do not set it: truncated=false with more than one page is the full answer.
- A cursor lives in this server process until newer answers push it out. Then call the tool again."""

log = logging.getLogger("ktest_mcp")

READ_HINT = ToolAnnotations(read_only_hint=True)


PROBE_TOOLS = frozenset(tool_names(ProbeTools))

# Not a size of an answer (thus not in Bounds): the characters of each argument value in the log line of a call.
AUDIT_VALUE = 60
CURSOR_CHARS = 6  # the characters of a cursor in the log line


class AuditedServer(MCPServer):
    """An MCPServer that writes one log line for each call of a tool, and sends each answer through the
    Pager.

    The line has the tool, the arguments (each value at most AUDIT_VALUE characters, as JSON; a cursor
    CURSOR_CHARS characters), the count and the names of the unknown arguments (as JSON, at most AUDIT_VALUE
    characters; never their values), the profile, the outcome and the characters of
    the answer. A page also has its number, the start of its cursor and the tool that gave the answer.

    - It refuses an argument that the tool does not have, before the call.
      Thus a long argument cannot push the other arguments out of the line.
    - With a RateLimit, it refuses a call over the limit.
    - A node tool (node_*) runs alone on its node. The calls for one node wait for each other.
    - The lock is the lock of the node that the Platform finds. A name and an address of one node share one lock.
    - A name that is not a node gets no lock. The tool refuses it.
    - A probe takes the locks of the nodes of its pods, sorted by name, after it finds the pods in the
      Kubernetes API. Thus two probes cannot wait for each other in a circle.
    - Each reply is one JSON text block (Pager.reply). A large answer goes in pages."""

    def __init__(self, profile: str, api: Platform, pager: Pager, rate_limit: RateLimit | None = None) -> None:
        """Make the server for the profile, the Platform and the Pager. It has no tools yet. Raises nothing."""
        super().__init__("ktest-mcp", instructions=INSTRUCTIONS)
        self.profile = profile
        self.api = api
        self.pager = pager
        self.rate_limit = rate_limit
        self.node_locks = NodeLocks()
        self.params: dict[str, set[str]] = {}  # the parameter names of each tool

    def add_tool_of(self, fn: Any, hint: ToolAnnotations) -> None:
        """Add a tool, and keep the names of its parameters for call_tool. The tool has no structured
        output: the reply is one text block. Returns nothing. Raises nothing."""
        self.params[fn.__name__] = set(inspect.signature(fn).parameters)
        self.add_tool(fn, annotations=hint, structured_output=False)

    async def lock_names(self, name: str, arguments: dict[str, Any]) -> list[str]:
        """Get the nodes whose locks a call takes, in the order to take them.

        Returns:
            A probe: the nodes of its pods, sorted. A node tool: its node. Else, or for a name that is not
            a node: [].

        Raises:
            ToolError: a probe cannot find a pod (probe_nodes)."""
        if name in PROBE_TOOLS:
            return await anyio.to_thread.run_sync(probe_nodes, self.api, name, arguments)
        node = arguments.get("node")
        found = self.api.node(node) if name.startswith("node_") and isinstance(node, str) else None
        return [found.name] if found is not None else []

    @override
    async def call_tool(self, name: str, arguments: dict[str, Any], context: Context[Any, Any] | None = None) -> Any:
        """Call the tool, as MCPServer does, make the reply with the Pager, and log the call.

        Returns:
            A CallToolResult with one text block: the JSON of the answer, or of one page of it.

        Raises:
            ToolError: as MCPServer.call_tool; the call has an argument that the tool does not have; the
                call is over the rate limit; or the Pager refuses the answer. The log line tells "error" then.
                An unexpected exception in the tool becomes a ToolError "internal error in <tool>: <type>:
                <message>"; the log has its traceback."""
        outcome, reply = "error", Reply("")
        known = self.params.get(name, set())
        unknown = [k for k in arguments if k not in known]
        try:
            if unknown:
                raise ToolError(f"{name}: {len(unknown)} arguments that the tool does not have")
            if self.rate_limit is not None and name in self.params:  # an unknown name adds no window
                self.rate_limit.count(name, time.monotonic())
            async with contextlib.AsyncExitStack() as stack:
                for node in await self.lock_names(name, arguments):
                    await stack.enter_async_context(self.node_locks.lock(node))
                result = await super().call_tool(name, arguments, context)
            text = first_text(result)
            if name == PAGE_TOOL:
                reply = page_reply(self.pager, arguments, text or "")
            else:
                reply = self.pager.reply(name, json.loads(text) if text is not None else None)
            outcome = "ok"
            return CallToolResult(content=[TextContent(type="text", text=reply.text)])
        except UnexpectedToolError as e:
            cause = e.__cause__ or e
            log.error("internal error in %s", name, exc_info=cause)
            raise ToolError(f"internal error in {name}: {type(cause).__name__}: {cause}") from cause
        finally:
            args = audit_args(arguments, known)
            page = (
                f" page={reply.page}/{reply.pages} cursor={reply.cursor[:CURSOR_CHARS]} origin={reply.origin}"
                if reply.page
                else ""
            )
            log.info(
                "call %s %s unknown=%d%s profile=%s %s size=%d%s",
                json.dumps(name)[:AUDIT_VALUE],  # JSON: a newline in the name cannot start a second log line
                args,
                len(unknown),
                f" {json.dumps(unknown)[:AUDIT_VALUE]}" if unknown else "",
                self.profile,
                outcome,
                len(reply.text),
                page,
            )


def first_text(result: Any) -> str | None:
    """Get the text of the first content block of a tool result.

    Returns:
        The text, or None if the result has no text block (a tool that returns null).

    Raises:
        Nothing."""
    content = result.content if isinstance(result, CallToolResult) else []
    return next((c.text for c in content if isinstance(c, TextContent)), None)


def page_reply(pager: Pager, arguments: dict[str, Any], text: str) -> Reply:
    """Make the reply of result_page for the log line: the page, the count of pages, the cursor and the tool
    of the snapshot.

    Returns:
        The Reply with the text of the page.

    Raises:
        Nothing."""
    cursor = arguments.get("cursor")
    found = pager.origin(cursor)
    if found is None or not isinstance(cursor, str):
        return Reply(text)
    return Reply(text, int(arguments.get("page") or 0), len(found.pages), cursor, found.tool)


def audit_args(arguments: dict[str, Any], known: set[str]) -> str:
    """Write the arguments of a call for the log line: each known argument, each value cut to
    AUDIT_VALUE characters (a value that is not a str as JSON first), a cursor to CURSOR_CHARS characters.

    Returns:
        The arguments as a JSON object.

    Raises:
        Nothing."""
    cut = {
        k: (v if isinstance(v, str) else json.dumps(v, default=str))[: CURSOR_CHARS if k == "cursor" else AUDIT_VALUE]
        for k, v in arguments.items()
        if k in known
    }
    return json.dumps(cut)


def build(name: str, profile: Profile, api: Platform, ci: concourse.Concourse | None = None) -> MCPServer:
    """Make the server with the tools and the settings of the profile.

    - name is the name of the profile for the log.
    - Without a Concourse, the server has no ci_builds and no ci_build_log.
    - With the rate_limit of the profile, each tool takes at most that many calls per minute.
    - Each profile has the tool result_page: the other pages of a large answer.
    - It logs the count of the tools and the names of the filters.

    Returns:
        The MCPServer. It does not run yet.

    Raises:
        Nothing."""
    ctx = ToolContext(api, profile, ci)
    skip = set() if ci is not None else {"ci_builds", "ci_build_log"}
    pager = Pager(profile.bounds)
    server = AuditedServer(name, api, pager, RateLimit(profile.rate_limit) if profile.rate_limit else None)
    counts = []
    for cls in profile.tools:
        toolset = cls(ctx)
        hint = ToolAnnotations(read_only_hint=cls.read_only)
        names = [n for n in tool_names(cls) if n not in skip]
        for tool in names:
            server.add_tool_of(getattr(toolset, tool), hint)
        counts.append(f"{len(names)} {cls.category}")
    server.add_tool_of(pager.result_page, READ_HINT)
    counts.append("1 page")
    total = sum(int(c.split()[0]) for c in counts)
    names = ", ".join(f.name for f in profile.filters) or "none"
    log.info("profile %s: %d tools (%s); filters: %s", name, total, ", ".join(counts), names)
    return server


def ssh_options(known_hosts: str | None) -> list[str]:
    """Get the ssh options for --known-hosts: check each host key against the file, and refuse a host
    that is not in it.

    Returns:
        StrictHostKeyChecking=yes and UserKnownHostsFile=<file>, or [] without a file (then ktest-api does
        not check the host keys).

    Raises:
        Nothing."""
    if known_hosts is None:
        return []
    return ["StrictHostKeyChecking=yes", f"UserKnownHostsFile={known_hosts}"]


def open_platform(a: argparse.Namespace, profile: Profile) -> Platform:
    """Open the Platform of the site from the options. The Limits of the profile go to the Platform:
    ktest-api enforces them. With --known-hosts, SSH checks the host keys.

    Returns:
        The Platform.

    Raises:
        NotFound: the kubeconfig or the inventory does not exist.
        KubeError: the kubeconfig is not valid.
        AnsibleError: the inventory is not valid.
        Refused: the Limits of the profile do not have the kind Node.
        Unreachable: the cluster does not answer.
        WaitTimeout: the cluster does not answer in time."""
    return Platform(
        inventory=a.inventory,
        ssh_key=a.ssh_key,
        kubeconfig=a.kubeconfig,
        context=a.context,
        user=a.user,
        ssh_options=ssh_options(a.known_hosts),
        share_connections=SharedConnectionConfig(),
        limits=profile.limits,
    )


def main() -> None:
    """Read the command line and run the server on stdio (or HTTP with --http) until it stops. A wrong argument
    stops the program with the usage text (exit code 2).

    Raises:
        NotFound: the kubeconfig or the inventory does not exist.
        KubeError: the kubeconfig is not valid.
        AnsibleError: the inventory is not valid.
        Refused: the Limits of the profile do not have the kind Node.
        Unreachable: the cluster does not answer.
        WaitTimeout: the cluster does not answer in time."""
    parser = argparse.ArgumentParser(prog="ktest-mcp", description=__doc__.split("\n\n", maxsplit=1)[0])
    parser.add_argument("--inventory", required=True, help="the Ansible inventory of the nodes")
    parser.add_argument("--user", help="the SSH user (default: from the inventory)")
    parser.add_argument("--ssh-key", help="the private SSH key of that user (default: $KTEST_SSH_KEY, else the agent)")
    parser.add_argument(
        "--known-hosts",
        metavar="FILE",
        help="check the SSH host keys against this known_hosts file, and refuse other hosts "
        "(default: no check of the host keys)",
    )
    parser.add_argument("--kubeconfig", required=True, help="the kubeconfig of the cluster")
    parser.add_argument("--context", help="the context of the kubeconfig")
    parser.add_argument(
        "--concourse-url", help="a Concourse for the tools ci_builds and ci_build_log (password: $CONCOURSE_PASSWORD)"
    )
    parser.add_argument("--concourse-user", default="ktest", help="a local Concourse user that can only read")
    parser.add_argument("--concourse-team", default="main")
    parser.add_argument(
        "--profile",
        choices=list(PROFILES),
        default="read",
        help="the tools and the limits of the server (default: read). read: only reads; Limits.read_only "
        "refuses each write action. diagnose: the read tools, probes between two pods and DNS from a pod. "
        "privileged-read: the read tools and node_file_sudo (reads a file as root), more paths, no secret filters",
    )
    parser.add_argument(
        "--http",
        type=http_address,
        metavar="HOST:PORT",
        help="serve MCP over HTTP at http://HOST:PORT/mcp, not over stdio (default host: 127.0.0.1)",
    )
    parser.add_argument(
        "--token-file",
        help="with --http: a file with the bearer token that each request must send (mode 600). "
        "It is necessary if the host is not loopback",
    )
    parser.add_argument(
        "--allowed-host",
        action="append",
        default=[],
        metavar="NAME",
        help="with --http: a host name or address (no port) that clients use for the server. "
        "The bind host and localhost are always allowed. Give the option once for each name",
    )
    a = parser.parse_args()
    token = None
    if a.token_file:
        if a.http is None:
            parser.error("--token-file needs --http")
        try:
            token = read_token(a.token_file)
        except (OSError, ValueError) as e:
            parser.error(f"--token-file: {e}")
    if a.http is not None and token is None and not loopback(a.http[0]):
        parser.error(f"--http {a.http[0]}: a host that is not loopback needs --token-file")
    ci = None
    if a.concourse_url:
        password = os.environ.get("CONCOURSE_PASSWORD")
        if password is None:
            parser.error("--concourse-url needs the environment variable CONCOURSE_PASSWORD")
        ci = concourse.Concourse(a.concourse_url, a.concourse_user, password, team=a.concourse_team)
    # stdout carries the MCP messages, so the log goes to stderr.
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    profile = PROFILES[a.profile]
    with open_platform(a, profile) as api:
        server = build(a.profile, profile, api, ci)
        if a.http is None:
            run_stdio(server)
            return
        host, port = a.http
        log.info("serve MCP at http://%s:%d/mcp", host, port)
        uvicorn.run(http_app(server, host, token, a.allowed_host), host=host, port=port, log_config=None)
