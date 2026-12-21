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
- In the profiles "read" (the default) and "diagnose", Limits.read_only refuses each write action of ktest-api.
- The profile "diagnose" also has the probes between two pods (ProbeTools).

The server is the limit. Give the agent only these tools: no shell, no file tools, no web.

Each call of a tool writes one line to stderr: the tool, the arguments, the profile, the outcome and
the size of the answer.
"""

import argparse
import inspect
import json
import logging
import os
import time
from typing import Any, override

import uvicorn
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.types import CallToolResult, ToolAnnotations

from ktest_api import Platform, concourse

from .http import http_address, http_app, loopback, read_token
from .limits import NodeLocks, RateLimit
from .profiles import PROFILES, Profile
from .probe import ProbeTools
from .tools import INSTRUCTIONS, ReadTools, tool_names

log = logging.getLogger("ktest_mcp")

READ_HINT = ToolAnnotations(read_only_hint=True)

# The hint and the name of each tool class.
# A probe sends test packets and changes no state: it has the read-only hint too.
HINTS: dict[type, ToolAnnotations] = {ReadTools: READ_HINT, ProbeTools: READ_HINT}

CATEGORIES: dict[type, str] = {ReadTools: "read", ProbeTools: "probe"}

AUDIT_VALUE = 60  # characters of each argument value in the log line of a call


class AuditedServer(MCPServer):
    """An MCPServer that writes one log line for each call of a tool.

    The line has the tool, the arguments (each value at most AUDIT_VALUE characters, as JSON), the count
    of unknown arguments, the profile, the outcome and the characters of the answer.

    - It refuses an argument that the tool does not have, before the call.
      Thus a long argument cannot push the other arguments out of the line.
    - With a RateLimit, it refuses a call over the limit.
    - A node tool (node_*) runs alone on its node. The calls for one node wait for each other.
    - The lock is the lock of the node that the Platform finds. A name and an address of one node share one lock.
    - A name that is not a node gets no lock. The tool refuses it."""

    def __init__(self, profile: str, api: Platform, rate_limit: RateLimit | None = None) -> None:
        """Make the server for the profile and the Platform. It has no tools yet. Raises nothing."""
        super().__init__("ktest-mcp", instructions=INSTRUCTIONS)
        self.profile = profile
        self.api = api
        self.rate_limit = rate_limit
        self.node_locks = NodeLocks()
        self.params: dict[str, set[str]] = {}  # the parameter names of each tool

    def add_tool_of(self, fn: Any, hint: ToolAnnotations) -> None:
        """Add a tool, and keep the names of its parameters for call_tool. Returns nothing. Raises
        nothing."""
        self.params[fn.__name__] = set(inspect.signature(fn).parameters)
        self.add_tool(fn, annotations=hint)

    @override
    async def call_tool(self, name: str, arguments: dict[str, Any], context: Context[Any, Any] | None = None) -> Any:
        """Call the tool, as MCPServer does, and log the call.

        Returns:
            The result of MCPServer.call_tool.

        Raises:
            ToolError: as MCPServer.call_tool; the call has an argument that the tool does not have; or the
                call is over the rate limit. The log line tells "error" then. An unexpected exception in
                the tool becomes a ToolError "internal error in <tool>: <type>: <message>"; the log has
                its traceback."""
        outcome, size = "error", 0
        known = self.params.get(name, set())
        unknown = [k for k in arguments if k not in known]
        try:
            if unknown:
                raise ToolError(f"{name}: {len(unknown)} arguments that the tool does not have")
            if self.rate_limit is not None:
                self.rate_limit.count(name, time.monotonic())
            node = arguments.get("node")
            found = self.api.node(node) if name.startswith("node_") and isinstance(node, str) else None
            if found is not None:
                async with self.node_locks.lock(found.name):
                    result = await super().call_tool(name, arguments, context)
            else:
                result = await super().call_tool(name, arguments, context)
            outcome, size = "ok", answer_size(result)
            return result
        except UnexpectedToolError as e:
            cause = e.__cause__ or e
            log.error("internal error in %s", name, exc_info=cause)
            raise ToolError(f"internal error in {name}: {type(cause).__name__}: {cause}") from cause
        finally:
            args = audit_args(arguments, known)
            log.info(
                "call %.60s %s unknown=%d profile=%s %s size=%d", name, args, len(unknown), self.profile, outcome, size
            )


def audit_args(arguments: dict[str, Any], known: set[str]) -> str:
    """Write the arguments of a call for the log line: each known argument, each value cut to
    AUDIT_VALUE characters (a value that is not a str as JSON first).

    Returns:
        The arguments as a JSON object.

    Raises:
        Nothing."""
    cut = {
        k: (v if isinstance(v, str) else json.dumps(v, default=str))[:AUDIT_VALUE]
        for k, v in arguments.items()
        if k in known
    }
    return json.dumps(cut)


def answer_size(result: Any) -> int:
    """Count the characters of the text of a tool result.

    Returns:
        The sum of the text of each content item, 0 if the result has no content.

    Raises:
        Nothing."""
    content = result.content if isinstance(result, CallToolResult) else []
    return sum(len(getattr(c, "text", "") or "") for c in content)


def build(name: str, profile: Profile, api: Platform, ci: concourse.Concourse | None = None) -> MCPServer:
    """Make the server with the tools and the settings of the profile.

    - name is the name of the profile for the log.
    - Without a Concourse, the server has no ci_build_log.
    - With the rate_limit of the profile, each tool takes at most that many calls per minute.
    - It logs the count of the tools.

    Returns:
        The MCPServer. It does not run yet.

    Raises:
        Nothing."""
    objects: dict[type, object] = {ReadTools: ReadTools(api, profile, ci), ProbeTools: ProbeTools(api)}
    skip = set() if ci is not None else {"ci_build_log"}
    server = AuditedServer(name, api, RateLimit(profile.rate_limit) if profile.rate_limit else None)
    counts = []
    for cls in profile.tools:
        names = [n for n in tool_names(cls) if n not in skip]
        for tool in names:
            server.add_tool_of(getattr(objects[cls], tool), HINTS[cls])
        counts.append(f"{len(names)} {CATEGORIES[cls]}")
    total = sum(int(c.split()[0]) for c in counts)
    log.info("profile %s: %d tools (%s)", name, total, ", ".join(counts))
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
        share_connections=True,
        limits=profile.limits,
    )


def main() -> None:
    """Read the command line and run the server on stdio (or HTTP with --http) until it stops. A wrong argument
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
        help="the tools and the limits of the server (default: read). read: only reads; Limits.read_only "
        "refuses each write action. diagnose: the read tools and probes between two pods",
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
            server.run("stdio")
            return
        host, port = a.http
        log.info("serve MCP at http://%s:%d/mcp", host, port)
        uvicorn.run(http_app(server, host, token, a.allowed_host), host=host, port=port, log_config=None)
