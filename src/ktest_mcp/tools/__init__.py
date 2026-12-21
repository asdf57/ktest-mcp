"""The toolsets of ktest-mcp. A toolset is a class whose public methods are tools.

Each module in this package holds one toolset and nothing else:
- read.py: ReadTools. They read and change nothing.
- probe.py: ProbeTools. The probes between two pods, and the DNS query from a pod.
- privileged_read.py: PrivilegedReadTools. The reads of a file as root, through sudo.
tests/tool_enforcement/test_toolsets.py fails if a module here holds more than its toolset.

The parts that the toolsets share are modules of ktest_mcp, not of this package:
- utils.py: ask(), plain(), bound(), literal(), check_match(), the pod lookup and the parsers.
- logs.py: the log search of k8s_logs and node_container_logs.
- rows.py: the JSON row of each ktest-api object.

This file holds the contract of a toolset (Toolset) and what the server gives it (ToolContext).
A toolset has:
- category: its name in the start log, for example "read".
- read_only: the MCP hint read_only_hint of each of its tools.
- __init__(ctx): it gets a ToolContext with the Platform, the profile and the Concourse.

To add a toolset:
1. Make the module tools/<name>.py with one class that has category, read_only and __init__(ctx).
2. Add the class to tools= of a profile in profiles.py.

The rules for each tool:
- A tool calls only methods of ktest-api that run a fixed command or a fixed API request.
- A tool never calls node.run() or netns.run().
- Only tools/probe.py sends a probe or a DNS query.
- Only tools/privileged_read.py passes sudo=True to ktest-api.
- Each call of ktest-api that can return much data gets its size from bound().
- Each Kubernetes object and each file goes through filtered() with the filters of the profile (filters/).

The static checks in tests/tool_enforcement/ (test_no_run.py, test_no_probe.py, test_no_sudo.py,
test_bounds.py, test_filters.py) scan each
module of ktest_mcp, except a short EXEMPT list in each test with the reason for each entry. A new module is in the
scan automatically."""

import dataclasses
from typing import TYPE_CHECKING, ClassVar, Protocol

from ktest_api import Platform, concourse

if TYPE_CHECKING:
    from ..profiles import Profile  # profiles.py imports this package for Toolset


@dataclasses.dataclass(frozen=True)
class ToolContext:
    """What the server gives each toolset when it starts.

    - api: the Platform of the site.
    - profile: the profile of the server.
    - ci: the Concourse. None: the server has no CI tool."""

    api: Platform
    profile: "Profile"
    ci: concourse.Concourse | None


class Toolset(Protocol):
    """The contract of a toolset: a class in tools/ whose public methods are tools.

    - category: the name of the toolset in the start log, for example "read".
    - read_only: the MCP hint read_only_hint of each tool of the toolset.
    - __init__ takes the ToolContext."""

    category: ClassVar[str]
    read_only: ClassVar[bool]

    def __init__(self, ctx: ToolContext) -> None: ...
