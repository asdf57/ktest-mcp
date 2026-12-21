"""ktest-mcp: an MCP server that gives an agent read tools on a site.

It is a consumer of ktest-api, as ktest is. It uses only the public API of ktest-api.
Start it with the command `ktest-mcp --inventory hosts.yaml --kubeconfig kubeconfig`.
The server is in ktest_mcp.server. The tools are in the package ktest_mcp.tools.
"""
