"""The toolsets of ktest-mcp. A toolset is a class whose public methods are tools.

The toolsets:
- read.py: ReadTools. They read and change nothing.
- probe.py: ProbeTools. The probes between two pods, and the DNS query from a pod.

The shared files:
- common.py: ToolContext, the contract Toolset, and the shared parts: ask(), plain(), bound(), the parsers.
- rows.py: the JSON row of each ktest-api object.

A toolset (see Toolset in common.py) has:
- category: its name in the start log, for example "read".
- read_only: the MCP hint read_only_hint of each of its tools.
- __init__(ctx): it gets a ToolContext with the Platform, the profile and the Concourse.

To add a toolset:
1. Make the file tools/<name>.py with a class that has category, read_only and __init__(ctx).
2. Add the class to tools= of a profile in profiles.py.

The rules for each tool:
- A tool calls only methods of ktest-api that run a fixed command or a fixed API request.
- A tool never calls node.run() or netns.run().
- Only probe.py sends a probe or a DNS query.
- Each call of ktest-api that can return much data gets its size from bound().

The static checks (tests/test_no_run.py, tests/test_no_probe.py, tests/test_bounds.py) scan each file in
this package. A new file is in the scan automatically. tests/test_toolsets.py checks the contract."""
