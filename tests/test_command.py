"""The command ktest-mcp, run as a process, as a user runs it."""

import subprocess
import sys
import unittest


def ktest_mcp(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "ktest_mcp", *args], capture_output=True, text=True, timeout=60, check=False
    )


class CommandTest(unittest.TestCase):
    def test_help(self) -> None:
        done = ktest_mcp("--help")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("usage: ktest-mcp [-h] --inventory INVENTORY", done.stdout)
        self.assertIn("It uses the public API of", done.stdout)
        self.assertIn("--profile {read,k8s-write}", done.stdout)
        self.assertNotIn("--allow-write", done.stdout)

    def test_an_unknown_profile_stops_the_start(self) -> None:
        done = ktest_mcp("--inventory", "hosts.yaml", "--profile", "admin")
        self.assertEqual(done.returncode, 2)
        self.assertIn("invalid choice: 'admin'", done.stderr)

    def test_a_wrong_http_address_stops_the_start(self) -> None:
        done = ktest_mcp("--inventory", "hosts.yaml", "--http", "0.0.0.0:x")
        self.assertEqual(done.returncode, 2)
        self.assertIn("give HOST:PORT", done.stderr)

    def test_a_concourse_needs_the_password(self) -> None:
        done = ktest_mcp("--inventory", "hosts.yaml", "--concourse-url", "https://ci.example")
        self.assertEqual(done.returncode, 2)
        self.assertIn("CONCOURSE_PASSWORD", done.stderr)
