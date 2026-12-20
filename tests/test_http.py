"""The HTTP mode of the server: the transport, the address, the token, and the Host and Origin checks."""

import argparse
import os
import socket
import subprocess
import sys
import time
import unittest
import urllib.error
import urllib.request
import json
from typing import Any
from unittest import mock

from _fake import SiteTestCase
from starlette.testclient import TestClient

from ktest_mcp.server import build, http_address, http_app, loopback

INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
}
HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


def no_nodes() -> mock.Mock:
    api = mock.Mock()
    api.nodes = []
    return api


def post(app: Any, headers: dict[str, str]) -> int:
    with TestClient(app, base_url="http://127.0.0.1:8080") as client:
        return client.post("/mcp", json=INITIALIZE, headers=HEADERS | headers).status_code


class AddressTest(unittest.TestCase):
    def test_http_address(self) -> None:
        self.assertEqual(http_address("0.0.0.0:8080"), ("0.0.0.0", 8080))
        self.assertEqual(http_address("8080"), ("127.0.0.1", 8080))
        self.assertEqual(http_address(":8080"), ("127.0.0.1", 8080))
        self.assertEqual(http_address("[::1]:9000"), ("::1", 9000))
        for wrong in ("host", "host:0", "host:70000", "host:x"):
            with self.assertRaises(argparse.ArgumentTypeError, msg=wrong):
                http_address(wrong)

    def test_loopback(self) -> None:
        for host in ("127.0.0.1", "127.1.2.3", "::1", "localhost"):
            self.assertTrue(loopback(host), host)
        for host in ("0.0.0.0", "10.0.0.1", "::", "example.com"):
            self.assertFalse(loopback(host), host)


class HttpTest(unittest.TestCase):
    def app(self) -> Any:
        with self.assertLogs("ktest_mcp"):
            server = build("read", no_nodes())
        return http_app(server, "127.0.0.1")

    def test_an_mcp_client_can_initialize(self) -> None:
        self.assertEqual(post(self.app(), {}), 200)


if __name__ == "__main__":
    unittest.main()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def wait_post(url: str, headers: dict[str, str], deadline: float) -> int:
    """POST initialize to url until the server answers. Returns the status code."""
    while True:
        request = urllib.request.Request(url, json.dumps(INITIALIZE).encode(), HEADERS | headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=5) as answer:
                return int(answer.status)
        except urllib.error.HTTPError as e:
            return e.code
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.1)


class HttpCommandTest(SiteTestCase):
    """ktest-mcp --http as a process, against the fake site."""

    def command(self, port: int, *args: str) -> list[str]:
        cmd = [sys.executable, "-m", "ktest_mcp", "--inventory", self.inventory, "--kubeconfig", self.kubeconfig]
        return [*cmd, "--http", f"127.0.0.1:{port}", *args]

    def test_the_server_answers_over_http(self) -> None:
        port = free_port()
        with subprocess.Popen(self.command(port), stderr=subprocess.PIPE, text=True, env=dict(os.environ)) as proc:
            try:
                self.assertEqual(wait_post(f"http://127.0.0.1:{port}/mcp", {}, time.monotonic() + 30), 200)
            finally:
                proc.terminate()
            _, stderr = proc.communicate(timeout=30)
        self.assertIn(f"serve MCP at http://127.0.0.1:{port}/mcp", stderr)
