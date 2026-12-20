"""An MCP server that gives an agent tools on a site. It uses the public API of ktest-api.

    ktest-mcp --inventory hosts.yaml [--profile read|k8s-write] [--http HOST:PORT]

The server talks MCP over stdio, or with --http over the streamable HTTP transport (path /mcp). Over
HTTP, --token-file gives a bearer token that each request must send. A host that is not loopback needs
the token. The server refuses a request whose Host or Origin header names a host that is not the bind
host, a localhost form, or an --allowed-host: a web page in a browser cannot call it (DNS rebinding).

The server offers the tools of one profile (profiles.py). In the profile "read" (the default), its
Kubernetes client is read-only (read_only=True). The server is the limit. Give the agent only these
tools: no shell, no file tools, no web. Each call of a tool goes to stderr: the tool, the arguments,
the profile and the size of the answer.
"""

import argparse
import json
import logging
import os
import time
from typing import Any, override

import uvicorn
from mcp.server.mcpserver import Context, MCPServer
from mcp.types import CallToolResult, ToolAnnotations

from ktest_api import Platform, concourse

from .http import http_address, http_app, loopback, read_token
from .limits import NodeLocks, RateLimit
from .profiles import PROFILES
from .tools import INSTRUCTIONS, K8sWriteTools, ReadTools, tool_names

log = logging.getLogger("ktest_mcp")

READ_HINT = ToolAnnotations(read_only_hint=True)

WRITE_HINT = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False)

# The hint and the name of each tool class.
HINTS: dict[type, ToolAnnotations] = {ReadTools: READ_HINT, K8sWriteTools: WRITE_HINT}

CATEGORIES: dict[type, str] = {ReadTools: "read", K8sWriteTools: "k8s-write"}

AUDIT_LIMIT = 200  # characters of the arguments in the log line of a call


class AuditedServer(MCPServer):
    """An MCPServer that writes one log line for each call of a tool: the tool, the arguments (at most
    200 characters, as JSON), the profile, the outcome and the characters of the answer. With a
    RateLimit, it refuses a call over the limit. A node tool (node_*) runs alone on its node: the calls
    for one node wait for each other, so heavy reads do not pile up. The lock is the lock of the node
    that the Platform finds: a name and an address of one node share one lock."""

    def __init__(self, profile: str, api: Platform, rate_limit: RateLimit | None = None) -> None:
        """Make the server for the profile and the Platform. It has no tools yet. Raises nothing."""
        super().__init__("ktest-mcp", instructions=INSTRUCTIONS)
        self.profile = profile
        self.api = api
        self.rate_limit = rate_limit
        self.node_locks = NodeLocks()

    @override
    async def call_tool(self, name: str, arguments: dict[str, Any], context: Context[Any, Any] | None = None) -> Any:
        """Call the tool, as MCPServer does, and log the call.

        Returns:
            The result of MCPServer.call_tool.

        Raises:
            ToolError: as MCPServer.call_tool, or the call is over the rate limit. The log line tells
                "error" then."""
        outcome, size = "error", 0
        try:
            if self.rate_limit is not None:
                self.rate_limit.count(name, time.monotonic())
            node = arguments.get("node")
            if name.startswith("node_") and isinstance(node, str):
                async with self.node_locks.lock(node_key(self.api, node)):
                    result = await super().call_tool(name, arguments, context)
            else:
                result = await super().call_tool(name, arguments, context)
            outcome, size = "ok", answer_size(result)
            return result
        finally:
            args = json.dumps(arguments, default=str)[:AUDIT_LIMIT]
            log.info("call %s %s profile=%s %s size=%d", name, args, self.profile, outcome, size)


def node_key(api: Platform, node: str) -> str:
    """The key of the lock of a node: the name of the node that the Platform finds by its name or its
    address.

    Returns:
        The name of the node. The value itself if the Platform has no such node: the tool then refuses
        the call.

    Raises:
        Nothing."""
    found = api.node(node)
    return found.name if found is not None else node


def answer_size(result: Any) -> int:
    """Count the characters of the text of a tool result.

    Returns:
        The sum of the text of each content item, 0 if the result has no content.

    Raises:
        Nothing."""
    content = result.content if isinstance(result, CallToolResult) else []
    return sum(len(getattr(c, "text", "") or "") for c in content)


def build(
    profile: str, api: Platform, ci: concourse.Concourse | None = None, rate_limit: int | None = None
) -> MCPServer:
    """Make the server with the tools of the profile. Without a Concourse: no ci_build_log. With
    rate_limit, each tool takes at most that many calls per minute. It logs the count of the tools.

    Returns:
        The MCPServer. It does not run yet.

    Raises:
        KeyError: the profile is not in PROFILES."""
    chosen = PROFILES[profile]
    objects: dict[type, object] = {
        ReadTools: ReadTools(api, ci, chosen.exclude_files),
        K8sWriteTools: K8sWriteTools(api),
    }
    skip = set() if ci is not None else {"ci_build_log"}
    server = AuditedServer(profile, api, RateLimit(rate_limit) if rate_limit else None)
    counts = []
    for cls in chosen.tools:
        names = [n for n in tool_names(cls) if n not in skip]
        for name in names:
            server.add_tool(getattr(objects[cls], name), annotations=HINTS[cls])
        counts.append(f"{len(names)} {CATEGORIES[cls]}")
    total = sum(int(c.split()[0]) for c in counts)
    log.info("profile %s: %d tools (%s)", profile, total, ", ".join(counts))
    return server


def positive(value: str) -> int:
    """Read a number of 1 or more for an option.

    Returns:
        The number.

    Raises:
        argparse.ArgumentTypeError: the value is not a number of 1 or more."""
    if not value.isdigit() or int(value) < 1:
        raise argparse.ArgumentTypeError(f"{value!r}: give a number of 1 or more")
    return int(value)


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


def open_platform(a: argparse.Namespace) -> Platform:
    """Open the Platform of the site from the options. In the profile read, its Kubernetes client is
    read-only. With --known-hosts, SSH checks the host keys.

    Returns:
        The Platform.

    Raises:
        NotFound: the kubeconfig or the inventory does not exist.
        KubeError: the kubeconfig is not valid.
        AnsibleError: the inventory is not valid.
        Unreachable: the cluster does not answer.
        WaitTimeout: the cluster does not answer in time."""
    return Platform(
        inventory=a.inventory,
        ssh_key=a.ssh_key,
        kubeconfig=a.kubeconfig,
        context=a.context,
        user=a.user,
        ssh_options=ssh_options(a.known_hosts),
        share_connections=True,
        read_only=a.profile == "read",
    )


def main() -> None:
    """Read the command line and run the server on stdio until the agent closes it. A wrong argument
    stops the program with the usage text (exit code 2).

    Raises:
        NotFound: the kubeconfig or the inventory does not exist.
        KubeError: the kubeconfig is not valid.
        AnsibleError: the inventory is not valid.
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
    parser.add_argument("--concourse-url", help="a Concourse for the tool ci_build_log (password: $CONCOURSE_PASSWORD)")
    parser.add_argument("--concourse-user", default="ktest", help="a local Concourse user that can only read")
    parser.add_argument("--concourse-team", default="main")
    parser.add_argument(
        "--profile",
        choices=list(PROFILES),
        default="read",
        help="the tools of the server (default: read). read: only reads, with a read-only Kubernetes client. "
        "k8s-write: also " + ", ".join(tool_names(K8sWriteTools)),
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
    parser.add_argument(
        "--rate-limit",
        type=positive,
        metavar="N",
        help="at most N calls of each tool in each minute (default: no limit)",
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
    with open_platform(a) as api:
        server = build(a.profile, api, ci, a.rate_limit)
        if a.http is None:
            server.run("stdio")
            return
        host, port = a.http
        log.info("serve MCP at http://%s:%d/mcp", host, port)
        uvicorn.run(http_app(server, host, token, a.allowed_host), host=host, port=port, log_config=None)
