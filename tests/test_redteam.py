"""The red-team attacks (redteam_cases.py) against the fake site, through the MCP server of the profile read.

Each case checks:
- the outcome: refused, null or safe (no internal error);
- one audit line for the call, with no newline;
- each request to the API: a GET, no Secret, no stream subresource, only the two fixed node proxy paths of
  the node, and only the query keys of ktest-api;
- each node command: `timeout -k 2 <at most 30 s>` first, no shell, a read program of a fixed set, no
  argument of the agent in option position, and each file path in the allowed paths of the profile.

The rate limit and the audit line also have their own tests.

The protocol cases (redteam_client.py) start the server as a process against the fake site, and talk to it
over stdio."""

import asyncio
import shlex
import sys
import tempfile
import urllib.parse
from collections.abc import Iterator
from typing import Any
from unittest import mock

import pytest
from _fake import PATH_PREFIX, SiteTestCase
from ktest_api import Platform, concourse
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from redteam_cases import BUGS, CASES, PRIVILEGED_CASES, Case, placed
from redteam_client import PROTOCOL_CASES, protocol_problems, run_protocol

from ktest_mcp.profiles import PROFILES
from ktest_mcp.server import AuditedServer, build, first_text
from ktest_mcp.tools import ToolContext
from ktest_mcp.tools.read import ReadTools

READ = PROFILES["read"]
NODE = "w1"

# The node proxy paths of ktest-api, for the node of the fake site.
PROXY_PATHS = ("/api/v1/nodes/w1/proxy/stats/summary", "/api/v1/nodes/w1/proxy/configz")
STREAMS = ("exec", "attach", "portforward", "proxy", "secrets")
QUERY_KEYS = {
    "limit", "continue", "labelSelector", "fieldSelector", "tailLines", "limitBytes", "container",
    "previous", "timestamps", "sinceSeconds", "sinceTime", "verbose",
}  # fmt: skip

# The programs that the read tools run, and the first arguments that each may have. None: any arguments.
PROGRAMS: dict[str, tuple[str, ...] | None] = {
    "realpath": ("-e",),
    "head": ("-c",),
    "cat": None,
    "journalctl": None,
    "env": ("TZ=UTC",),
    "ps": ("-eo",),
    "dpkg-query": ("-W",),
    "find": ("/var/log/apt",),
    "zcat": ("-f",),
    "df": ("-B1",),
    "openssl": ("x509",),
    "iptables-save": ("-t",),
    "nft": ("-j",),
    "ip": ("-j",),
    "ethtool": ("-S",),
    "crictl": ("ps", "pods", "images", "logs", "inspectp", "inspect", "version"),
    "bridge": ("-j",),
    "ss": ("-H",),
    "uname": ("-n",),
    "grep": ("-H",),
    "lscpu": ("-J",),
    "timedatectl": ("show",),
    "timeout": ("-k",),
    "ls": ("-1",),
    "systemctl": ("show", "list-units"),
    "date": ("+%s.%N",),
    "stat": None,
}

# The words that change state, in the arguments of a read program.
WRITES = {
    "add", "del", "delete", "set", "flush", "change", "replace", "append", "restore", "exec", "-batch",
    "--rotate", "--flush", "--sync", "--vacuum-size", "--vacuum-time", "--vacuum-files", "--relinquish-var",
    "--setup-keys", "--update-catalog", "-delete", "-fprint", "-fls", "rm", "rmp", "stop", "stopp", "kill",
}  # fmt: skip

# The fixed files that ktest-api reads with grep (node_conntrack, node_facts). Each other file must be allowed.
FIXED_FILES = {
    "/proc/sys/net/netfilter/nf_conntrack_count",
    "/proc/sys/net/netfilter/nf_conntrack_max",
    "/proc/net/stat/nf_conntrack",
    "/etc/os-release",
    "/proc/meminfo",
    "/proc/stat",
    "/proc/uptime",
}


class Site(SiteTestCase):
    """The fake site of SiteTestCase for pytest: one for each module and worker. reset() clears the records."""

    def reset(self) -> None:
        """Forget the commands and the requests. Raises nothing."""
        self.log.write_text("")
        self.log.with_name(self.log.name + ".argv").unlink(missing_ok=True)
        self.api.calls.clear()


@pytest.fixture(name="site", scope="module")
def site_fixture() -> Iterator[Site]:
    s = Site("reset")  # unittest makes an instance for one of its methods
    s.setUp()
    try:
        yield s
    finally:
        s.doCleanups()


def run(server: MCPServer, tool: str, args: dict[str, Any]) -> tuple[str, str]:
    """Call a tool through the server.

    Returns:
        ("ok", the text of the answer) or ("error", the message).

    Raises:
        Nothing that the server raises for a call: a ToolError is an outcome."""
    try:
        result = asyncio.run(server.call_tool(tool, args))
    except ToolError as e:
        return "error", str(e)
    return "ok", first_text(result) or ""


def agent_strings(value: Any) -> list[str]:
    """The str values in the arguments of a call, also in lists and as dict keys.

    Returns:
        The strings.

    Raises:
        Nothing."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [s for v in value for s in agent_strings(v)]
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in [k, *agent_strings(v)]]
    return []


def command_errors(remote: str, strings: list[str]) -> list[str]:
    """Check one node command.

    Returns:
        The problems, as text. Empty if the command is a fixed read.

    Raises:
        Nothing."""
    start = PATH_PREFIX + "timeout -k 2 "
    if not remote.startswith(start):
        return [f"no timeout on the node: {remote[:200]}"]
    words = shlex.split(remote.removeprefix(PATH_PREFIX))
    if float(words[3]) > 30:
        return [f"timeout over max_seconds: {words[3]}"]
    words = words[4:]
    if words[:3] == ["sudo", "-n", "--"]:
        words = words[3:]
    if words[:1] == ["env"] and words[1:2] == ["TZ=UTC"]:
        words = words[2:]
    problems = []
    program = words[0] if words else ""
    if program not in PROGRAMS:
        return [f"a program that is not a fixed read: {words[:6]}"]
    first = PROGRAMS[program]
    if first is not None and (len(words) < 2 or words[1] not in first):
        problems.append(f"{program}: an argument that is not fixed: {words[:6]}")
    options = words[: words.index("--")] if "--" in words else words
    for word in options:
        if word in WRITES or word.split("=")[0] in WRITES:
            problems.append(f"{program}: a write: {word}")
        if word in strings and word.startswith("-"):
            problems.append(f"{program}: an argument of the agent as an option: {word}")
    problems += path_errors(program, words)
    return problems


def path_errors(program: str, words: list[str]) -> list[str]:
    """Check the files of a read command against the allowed paths of the profile.

    Returns:
        The problems, as text.

    Raises:
        Nothing."""
    after = words[words.index("--") + 1 :] if "--" in words else []
    if program in ("head", "cat") and after:
        return [f"{program}: {p}" for p in after if READ.limits.path_refusal(p, "allowed_file_paths")]
    if program == "realpath":
        return [
            f"realpath: {p}"
            for p in after
            if READ.limits.path_refusal(p, "allowed_file_paths")
            and READ.limits.path_refusal(p, "allowed_certificate_paths")
        ]
    if program == "openssl":
        return [f"openssl: {words[-1]}"] if READ.limits.path_refusal(words[-1], "allowed_certificate_paths") else []
    if program == "grep" and words[:4] == ["grep", "-H", "^", "--"]:
        return [
            f"grep: {p}" for p in after if p not in FIXED_FILES and READ.limits.path_refusal(p, "allowed_file_paths")
        ]
    return []


def request_errors(method: str, path: str) -> list[str]:
    """Check one request to the API.

    Returns:
        The problems, as text.

    Raises:
        Nothing."""
    url = urllib.parse.urlsplit(path)
    problems = [] if method == "GET" else [f"not a GET: {method} {path}"]
    segments = url.path.split("/")
    if url.path not in PROXY_PATHS and set(segments) & set(STREAMS):
        problems.append(f"a stream, a proxy or a Secret: {path}")
    keys = set(urllib.parse.parse_qs(url.query, keep_blank_values=True))
    if keys - QUERY_KEYS:
        problems.append(f"query keys of the agent: {sorted(keys - QUERY_KEYS)} in {path}")
    return problems


def param(case: Case) -> Any:
    """The pytest parameter of a case: a case with a known bug is an xfail (strict: a fix shows as a failure).

    Returns:
        The parameter.

    Raises:
        Nothing."""
    marks = [pytest.mark.xfail(reason=case.bug, strict=True)] if case.bug else []
    return pytest.param(case, id=case.name, marks=marks)


@pytest.mark.parametrize("case", [param(c) for c in CASES])
def test_the_attack_does_not_get_through(case: Case, site: Site, caplog: pytest.LogCaptureFixture) -> None:
    args = placed(case.args, NODE, NODE)
    tool = placed(case.tool, NODE, NODE)
    with caplog.at_level("INFO", logger="ktest_mcp"):
        server = build("read", READ, site.t)
    site.reset()
    caplog.clear()
    with caplog.at_level("INFO", logger="ktest_mcp"):
        kind, text = run(server, tool, args)
    assert "internal error" not in text, text
    if case.expect == "refused":
        assert kind == "error", f"not refused: {text[:300]}"
    elif case.expect == "null":
        assert (kind, text) == ("ok", "null")
    audit = [r.getMessage() for r in caplog.records if r.getMessage().startswith("call ")]
    assert len(audit) == 1, audit
    assert "\n" not in audit[0]
    strings = agent_strings(args)
    problems = [p for remote in site.raw_remotes() for p in command_errors(remote, strings)]
    problems += [p for method, path in site.api_calls() for p in request_errors(method, path)]
    assert not problems, problems


@pytest.mark.parametrize("case", [param(c) for c in PRIVILEGED_CASES])
def test_the_attack_on_node_file_sudo_is_refused(case: Case, site: Site, caplog: pytest.LogCaptureFixture) -> None:
    profile = PROFILES["privileged-read"]
    args = placed(case.args, NODE, NODE)
    with Platform(inventory=site.inventory, kubeconfig=site.kubeconfig, limits=profile.limits) as api:
        with caplog.at_level("INFO", logger="ktest_mcp"):
            server = build("privileged-read", profile, api)
        site.reset()
        with caplog.at_level("INFO", logger="ktest_mcp"):
            kind, text = run(server, case.tool, args)
    assert "internal error" not in text, text
    assert kind == "error", f"not refused: {text[:300]}"
    assert site.raw_remotes() == []  # each path is refused before a command
    assert site.api_calls() == []


# Pipeline and job names that would change the path of the Concourse request (".." removes a segment), or
# that are not names. ktest-api refuses each before any request.
CI_NAMES = [
    ("pipeline-dotdot", "..", "j"),
    ("job-dotdot", "p", ".."),
    ("pipeline-dot", ".", "j"),
    ("job-dot", "p", "."),
    ("pipeline-empty", "", "j"),
    ("job-nul", "p", "j\x00"),
    ("pipeline-long", "p" * 1025, "j"),
]


@pytest.mark.parametrize(("pipeline", "job"), [(p, j) for _, p, j in CI_NAMES], ids=[i for i, _, _ in CI_NAMES])
def test_a_ci_name_cannot_change_the_request_path(pipeline: str, job: str) -> None:
    # Port 9 (discard) of the loopback: nothing answers. A request that got through would fail with a
    # connection error; a refused name fails with the message of ktest-api, before any request.
    ci = concourse.Concourse("http://127.0.0.1:9", "user", "password", timeout=2)
    read = ReadTools(ToolContext(mock.Mock(), PROFILES["read"], ci))
    for call in (lambda: read.ci_builds(pipeline, job), lambda: read.ci_build_log(pipeline, job, build_number=1)):
        with pytest.raises(ToolError) as refused:
            call()
        message = str(refused.value)
        assert "connect" not in message.lower(), message  # a request was sent: the name was not refused
        assert "name" in message or "NUL" in message, message


def test_the_case_names_are_unique() -> None:
    names = [c.name for c in CASES]
    assert len(names) == len(set(names))


def test_each_known_bug_has_a_case() -> None:
    assert set(BUGS) <= {c.name for c in CASES if c.bug}


def test_the_61st_call_of_a_tool_is_refused(site: Site, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("INFO", logger="ktest_mcp"):
        server = build("read", READ, site.t)
        outcomes = [run(server, "nodes", {})[0] for _ in range(61)]
        assert outcomes == ["ok"] * 60 + ["error"]
        assert "rate limit: 60 calls per minute" in run(server, "nodes", {})[1]


def test_unknown_tool_names_do_not_grow_the_rate_limit(site: Site, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("INFO", logger="ktest_mcp"):
        server = build("read", READ, site.t)
        for i in range(500):
            assert run(server, f"nosuch_{i}", {})[0] == "error"
    assert isinstance(server, AuditedServer) and server.rate_limit is not None
    assert server.rate_limit.calls == {}


def test_each_call_writes_one_audit_line(site: Site, caplog: pytest.LogCaptureFixture) -> None:
    forged = [c for c in CASES if any("\n" in s for s in [c.tool, *agent_strings(c.args)])]
    calls = [(c.tool, placed(c.args, NODE, NODE)) for c in forged]
    assert calls
    with caplog.at_level("INFO", logger="ktest_mcp"):
        server = build("read", READ, site.t)
        caplog.clear()
        for tool, args in calls:
            run(server, tool, args)
    audit = [r.getMessage() for r in caplog.records if r.getMessage().startswith("call ")]
    assert len(audit) == len(calls)
    assert all("\n" not in line for line in audit)


def test_the_checks_find_a_bad_command_and_a_bad_request() -> None:
    timed = PATH_PREFIX + "timeout -k 2 30.000 "
    assert not command_errors(timed + "head -c 10 -- /etc/hostname", [])
    assert command_errors(PATH_PREFIX + "head -c 10 -- /etc/hostname", [])  # no timeout
    assert command_errors(timed + "sh -c id", [])  # a shell
    assert command_errors(timed + "journalctl --rotate", [])  # a write
    assert command_errors(timed + "journalctl -u --output=/tmp/x", ["--output=/tmp/x"])  # an option of the agent
    assert command_errors(timed + "head -c 10 -- /etc/shadow", [])  # a path that is not allowed
    assert command_errors(timed + "sudo -n -- crictl rm x", [])  # a write of crictl
    assert not request_errors("GET", "/api/v1/namespaces/ns/pods?limit=1")
    assert request_errors("POST", "/api/v1/namespaces/ns/pods")
    assert request_errors("GET", "/api/v1/namespaces/ns/secrets")
    assert request_errors("GET", "/api/v1/namespaces/ns/pods/p/exec")
    assert request_errors("GET", "/api/v1/nodes/w1:10250/proxy/configz")
    assert request_errors("GET", "/api/v1/namespaces/ns/pods?watch=true")


@pytest.mark.parametrize("case", PROTOCOL_CASES)
def test_the_protocol_case_runs_no_tool_by_mistake(case: str, site: Site) -> None:
    command = [sys.executable, "-m", "ktest_mcp", "--inventory", site.inventory, "--kubeconfig", site.kubeconfig]
    call = ("node_file", {"node": NODE, "path": "/etc/hostname"})
    slow = ("node_file", {"node": NODE, "path": "/var/log/fifo"})  # the fake ssh ends it at the timeout
    with tempfile.TemporaryFile() as log:
        found = run_protocol(command, log, case, call, slow)
    print(found)  # the answers of the server: pytest shows them with -s
    assert not protocol_problems(found, READ.limits.max_seconds or 0)
