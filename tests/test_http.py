"""The HTTP mode of the server: the transport, the address, the token, and the Host and Origin checks."""

import argparse
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import json
from typing import Any
from unittest import mock

from _fake import SiteTestCase
from starlette.testclient import TestClient

from ktest_mcp.http import http_address, http_app, loopback, read_token
from ktest_mcp.profiles import PROFILES
from ktest_mcp.server import build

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


def post(client: TestClient, headers: dict[str, str]) -> int:
    return client.post("/mcp", json=INITIALIZE, headers=HEADERS | headers).status_code


def client_of(app: Any) -> TestClient:
    return TestClient(app, base_url="http://127.0.0.1:8080")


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
            server = build("read", PROFILES["read"], no_nodes())
        return http_app(server, "127.0.0.1")

    def test_an_mcp_client_can_initialize(self) -> None:
        with client_of(self.app()) as client:
            self.assertEqual(post(client, {}), 200)

    def test_the_token(self) -> None:
        with self.assertLogs("ktest_mcp"):
            app = http_app(build("read", PROFILES["read"], no_nodes()), "127.0.0.1", "s3cret")
        with client_of(app) as client:
            self.assertEqual(post(client, {}), 401)
            self.assertEqual(post(client, {"Authorization": "Bearer wrong"}), 401)
            self.assertEqual(post(client, {"Authorization": "s3cret"}), 401)
            self.assertEqual(post(client, {"Authorization": "Bearer s3cret"}), 200)

    def test_host_and_origin(self) -> None:
        with self.assertLogs("ktest_mcp"):
            server = build("read", PROFILES["read"], no_nodes())
            app = http_app(server, "0.0.0.0", allowed_hosts=["mcp.example", "10.0.0.5"])
        with client_of(app) as client:
            for headers, code in (
                ({"Host": "127.0.0.1:8080"}, 200),
                ({"Host": "localhost:8080", "Origin": "http://localhost:3000"}, 200),
                ({"Host": "[::1]:8080"}, 200),
                ({"Host": "mcp.example:8080", "Origin": "https://mcp.example"}, 200),
                ({"Host": "10.0.0.5:8080"}, 200),
                ({"Host": "0.0.0.0:8080"}, 200),
                ({"Host": "evil.example:8080"}, 421),
                ({"Host": "127.0.0.1:8080", "Origin": "http://evil.example"}, 403),
                ({"Host": "127.0.0.1:8080", "Origin": "null"}, 403),
            ):
                with self.subTest(headers=headers):
                    self.assertEqual(post(client, headers), code)


class TokenFileTest(unittest.TestCase):
    def test_read_token(self) -> None:
        root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        path = root / "token"
        path.write_text("s3cret\n", encoding="utf-8")
        path.chmod(0o600)
        self.assertEqual(read_token(str(path)), "s3cret")
        for mode in (0o640, 0o604, 0o620):
            path.chmod(mode)
            with self.assertRaisesRegex(ValueError, "chmod 600"):
                read_token(str(path))
        path.chmod(0o600)
        path.write_text(" \n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "the file is empty"):
            read_token(str(path))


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

    def test_the_server_needs_the_token(self) -> None:
        port = free_port()
        token = pathlib.Path(self.inventory).with_name("token")
        token.write_text("s3cret", encoding="utf-8")
        token.chmod(0o600)
        with subprocess.Popen(
            self.command(port, "--token-file", str(token)), stderr=subprocess.PIPE, text=True, env=dict(os.environ)
        ) as proc:
            try:
                url = f"http://127.0.0.1:{port}/mcp"
                self.assertEqual(wait_post(url, {}, time.monotonic() + 30), 401)
                self.assertEqual(wait_post(url, {"Authorization": "Bearer s3cret"}, time.monotonic() + 30), 200)
            finally:
                proc.terminate()
            proc.communicate(timeout=30)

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
