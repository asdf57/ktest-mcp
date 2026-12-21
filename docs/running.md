# Running the server

This document tells how to start ktest-mcp: the options, HTTP mode and the audit line.
It also tells how to run the server in a container.

## Start the server

```sh
ktest-mcp --inventory hosts.yaml --ssh-key ssh_key --kubeconfig kubeconfig
```

- The server uses stdio by default.
- The client of the agent starts the server and talks to it through a pipe.
- `python -m ktest_mcp` is the same as `ktest-mcp`.

### Bad frames over stdio

Over stdio, the server answers two kinds of bad frame with one JSON-RPC error (code -32600).
It runs no tool for them:

- a JSON-RPC batch array (also the empty array). MCP removed batches in the 2025-06-18 spec.
- a request with an id that the session already used. The server runs the first request with that id only.

The streamable HTTP transport of the MCP SDK already answers a batch with the same error.

## Options

### The site

- `--inventory FILE`: the Ansible inventory of the nodes. This option is necessary.
- `--kubeconfig FILE`: the kubeconfig of the cluster. This option is necessary.
- `--context NAME`: the context of the kubeconfig. The default is the `current-context` of the kubeconfig.

The server does not read `$KTEST_INVENTORY` or `$KTEST_KUBECONFIG`.
Give the two options.

### SSH

- `--user NAME`: the SSH user. The default user comes from the inventory.
- `--ssh-key FILE`: the private key of the SSH user.
  - The default is `$KTEST_SSH_KEY`.
  - Without it, SSH uses the SSH agent.
- `--known-hosts FILE`: SSH checks the host key of each node against this known_hosts file.
  - SSH refuses a node that is not in the file, or that has a different key.
  - Without this option, SSH does not check the host keys.

### Concourse

These options are only for the tools `ci_builds` and `ci_build_log`.

- `--concourse-url URL`: the Concourse. The server reads the password from `$CONCOURSE_PASSWORD`.
- `--concourse-user NAME`: a local Concourse user that can only read. The default is `ktest`.
- `--concourse-team NAME`: the team. The default is `main`.

### The profile

- `--profile NAME`: the profile: `read` (the default), `diagnose` or `privileged-read`. See [Profiles](profiles.md).

### HTTP

- `--http HOST:PORT`: serve MCP over HTTP at `http://HOST:PORT/mcp`, not over stdio.
  - This is the streamable HTTP transport of MCP.
  - `--http 8080` uses the host `127.0.0.1`.
- `--token-file FILE`: the file with the bearer token. See [HTTP mode](#http-mode).
- `--allowed-host NAME`: a host name or address that the clients use for the server. See [HTTP mode](#http-mode).

## HTTP mode

Only the HTTP mode needs a token.
In stdio mode, the client starts the server, and no other process can talk to it.

### The token

- With `--token-file`, each request must send the token as `Authorization: Bearer <token>`.
- A request without the correct token gets 401. No tool runs.
- Only the owner of the token file may have access to it (for example mode 600). Else the server does not start.
- A host that is not loopback (for example `0.0.0.0`) needs a token file. Else the server does not start.

### The Host and Origin checks

- The server refuses a request with a `Host` header for an unknown host (421).
- The server refuses a request with an `Origin` header for an unknown host (403).
- Thus a web page in a browser cannot call the server (DNS rebinding).
- The bind host and the localhost forms are always known.
- `--allowed-host NAME` adds a known name or address. Give it without a port.
- Give `--allowed-host` one time for each name.

## The audit line

The server writes one log line to stderr for each call of a tool.
The line has:

- the tool name, as a JSON string cut to 60 characters (a newline in a name cannot start a second line),
- the arguments as JSON, each value cut to 60 characters,
- the count and the names of the unknown arguments, as JSON, cut to 60 characters (never their values),
- the profile,
- `ok` or `error`,
- the size of the reply.

A page also has:

- `page=I/N`,
- the first 6 characters of its cursor,
- the tool that gave the answer.

For example: `... ok size=19873 page=7/7 cursor=Xc81Qe origin=node_journal`.

The log line shows only the first 6 characters of the `cursor` argument of `result_page`.

The server refuses an argument that the tool does not have, before the call.
Thus a long value cannot push the other arguments out of the line.

### The start line

At start, the server writes the profile, the count of its tools and the names of its filters to stderr.
For example:

- `profile read: 48 tools (47 read, 1 page); filters: k8s.managed_fields, k8s.secrets, files.secrets`
  (without a Concourse),
- `profile diagnose: 53 tools (49 read, 3 probe, 1 page); filters: k8s.managed_fields, k8s.secrets, files.secrets`,
- `profile privileged-read: 51 tools (49 read, 1 privileged_read, 1 page); filters: k8s.managed_fields`.

## Run the server in a container

The `Dockerfile` makes an image that serves MCP over HTTP on port 8080.

- One container serves one profile.
- For two profiles, run two containers with different ports and different tokens.
- The container runs as a user that is not root.

### Build the image

Give your user ID, so that the container user can read the files that you mount:

```sh
docker build --build-arg UID="$(id -u)" -t ktest-mcp .
```

### Make the token file

Make a token file that only you can read:

```sh
head -c 32 /dev/urandom | base64 > token
chmod 600 token
```

### Make the known_hosts file

The image starts the server with `--known-hosts`.
Thus SSH refuses a node that is not in the known_hosts file.

Copy the lines of the nodes from a known_hosts file that you trust:

```sh
for node in node1 node2; do ssh-keygen -F "$node" -f ~/.ssh/known_hosts | grep -v '^#'; done > known_hosts
```

Or get the keys with a scan, then check them:

1. Get the keys with `ssh-keyscan node1 node2 > known_hosts`.
2. Show each fingerprint with `ssh-keygen -lf known_hosts`.
3. On the node, show its fingerprint with `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`.
4. Compare the two fingerprints.

For a node on a port other than 22, the line starts with `[address]:port`.

### Run the container

Mount these files read-only, at the paths of the command of the image:

- the inventory,
- the SSH key,
- the known_hosts file,
- the kubeconfig,
- the token file.

```sh
docker run -d --name ktest-mcp -p 127.0.0.1:8080:8080 -e PROFILE=read \
  -v "$PWD/hosts.yaml:/etc/ktest-mcp/inventory.yaml:ro" \
  -v "$PWD/ssh_key:/etc/ktest-mcp/ssh_key:ro" \
  -v "$PWD/known_hosts:/etc/ktest-mcp/known_hosts:ro" \
  -v "$PWD/kubeconfig:/etc/ktest-mcp/kubeconfig:ro" \
  -v "$PWD/token:/run/secrets/ktest-mcp-token:ro" \
  ktest-mcp
```

The image runs this command:

```sh
ktest-mcp --inventory /etc/ktest-mcp/inventory.yaml --ssh-key /etc/ktest-mcp/ssh_key \
  --known-hosts /etc/ktest-mcp/known_hosts --kubeconfig /etc/ktest-mcp/kubeconfig --http 0.0.0.0:8080 \
  --token-file /run/secrets/ktest-mcp-token --profile "${PROFILE:-read}"
```

- `PROFILE` selects the profile: `read` (the default), `diagnose` or `privileged-read`.
- To use other options, give the full command after the image name.
- If the clients use a name for the server, add `--allowed-host <name>`.

### Connect a client

The client sends the token in each request. For example, in Claude Code:

```sh
claude mcp add --transport http ktest http://127.0.0.1:8080/mcp --header "Authorization: Bearer $(cat token)"
```

### Keep the agent out of the container

The agent must have no access to the container, to its files, or to Docker.
With such access, the agent can read the SSH key, the kubeconfig and the token.
Then the agent can go around the server.
