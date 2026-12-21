# Development

This document tells how to add a toolset or a profile.
It also gives the layout of the code and the make targets.

## Add a toolset

A toolset is a class in `src/ktest_mcp/tools/`. Each public method is a tool.

1. Make the file `tools/<name>.py` with a class that has:
   - `category`: its name in the start log, for example `"read"`.
   - `read_only`: the MCP hint `read_only_hint` of each of its tools.
   - `__init__(self, ctx: ToolContext)`: the Platform, the profile and the Concourse.
2. Add the class to `tools=` of a profile in `profiles.py`.

Each module in `tools/` holds one toolset and nothing else. Put a shared helper in `utils.py`.

### The static checks

- The static checks scan each module of `ktest_mcp`.
- Each test has a short exempt list, with a reason for each entry.
- A new module is in the scan automatically.

`tests/tool_enforcement/test_toolsets.py` fails if:

- a toolset breaks the contract,
- a module in `tools/` holds more than its toolset,
- no profile has a toolset.

## Add a profile

1. Add an entry to `PROFILES` in `profiles.py`: the name and a `Profile`.
2. Give each field of `Profile`, `Limits` and `Bounds`. They have no defaults.
3. Select the toolsets in `tools=`.
4. Keep `read_only=True` in `Limits`, unless a toolset of the profile must write.
5. Set `redact`. `True` removes the secret values from the answers. See [Redaction](profiles.md#redaction).
6. Start the server with `--profile <name>`.

For the settings of a profile, see [Profiles](profiles.md).

## Layout

The layout of `src/ktest_mcp/`:

- `server.py`: the command line, the server with its audit line, the instructions for the agent, and `main`.
- `profiles.py`: the profiles (`Profile`, `PROFILES`) and the allowed file paths.
- `pages.py`: the pages of a large answer (`Pager`) and the tool `result_page`.
- `tools/`: the toolsets, one in each module. `__init__.py` holds the contract (`Toolset`, `ToolContext`).
  - `read.py`: the read tools (`ReadTools`).
  - `probe.py`: the probe tools (`ProbeTools`) of the profile `diagnose`.
  - `privileged_read.py`: `node_file_sudo` (`PrivilegedReadTools`) of the profile `privileged-read`.
- `utils.py`: the parts that the toolsets share: `ask()`, `plain()`, `bound()`, the pod lookup and the parsers.
- `logs.py`: the log search of `k8s_logs` and `node_container_logs`.
- `rows.py`: the JSON row of each ktest-api object.
- `redact.py`: the kinds of `k8s_get` and `k8s_list`, and the removal of secret values and key material.
- `limits.py`: the limits that ktest-mcp enforces itself: the rate limit, and the lock of each node of a probe.
- `http.py`: the HTTP mode: the address, the token, and the Host and Origin checks.

## Make targets

```sh
make test    # ty, ruff check, pylint (the checks that ruff and ty do not have), ruff format, unit tests with coverage
make fmt     # format the code with ruff format
make redteam # the red-team attacks against a real cluster
```

For `make redteam`, see [Red-team tests](hardening.md#red-team-tests).

## Update ktest-api

ktest-mcp gets ktest-api from git (the branch main). To use a new main of ktest-api:

```sh
UV_NO_GITHUB_FAST_PATH=1 uv lock --upgrade-package ktest-api --refresh-package ktest-api
```
