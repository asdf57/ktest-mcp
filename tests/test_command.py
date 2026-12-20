"""The command ktest-mcp, run as a process, as a user runs it."""

import pathlib
import subprocess
import sys
import tempfile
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
        self.assertIn("--kubeconfig KUBECONFIG", done.stdout)
        self.assertIn("It uses the public API of", done.stdout)
        self.assertIn("--profile {read,k8s-write}", done.stdout)
        self.assertNotIn("--allow-write", done.stdout)

    def test_an_unknown_profile_stops_the_start(self) -> None:
        done = ktest_mcp("--inventory", "hosts.yaml", "--kubeconfig", "kubeconfig", "--profile", "admin")
        self.assertEqual(done.returncode, 2)
        self.assertIn("invalid choice: 'admin'", done.stderr)

    def test_a_wrong_http_address_stops_the_start(self) -> None:
        done = ktest_mcp("--inventory", "hosts.yaml", "--kubeconfig", "kubeconfig", "--http", "0.0.0.0:x")
        self.assertEqual(done.returncode, 2)
        self.assertIn("give HOST:PORT", done.stderr)

    def test_a_host_that_is_not_loopback_needs_a_token(self) -> None:
        done = ktest_mcp("--inventory", "hosts.yaml", "--kubeconfig", "kubeconfig", "--http", "0.0.0.0:8080")
        self.assertEqual(done.returncode, 2)
        self.assertIn("a host that is not loopback needs --token-file", done.stderr)

    def test_a_token_file_that_others_can_read_stops_the_start(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            path = pathlib.Path(root) / "token"
            path.write_text("s3cret", encoding="utf-8")
            path.chmod(0o644)
            done = ktest_mcp(
                "--inventory",
                "hosts.yaml",
                "--kubeconfig",
                "kubeconfig",
                "--http",
                "0.0.0.0:8080",
                "--token-file",
                str(path),
            )
            self.assertEqual(done.returncode, 2)
            self.assertIn("the group or other users have access (mode 644)", done.stderr)
            done = ktest_mcp("--inventory", "hosts.yaml", "--kubeconfig", "kubeconfig", "--token-file", str(path))
            self.assertIn("--token-file needs --http", done.stderr)

    def test_a_wrong_rate_limit_stops_the_start(self) -> None:
        done = ktest_mcp("--inventory", "hosts.yaml", "--kubeconfig", "kubeconfig", "--rate-limit", "0")
        self.assertEqual(done.returncode, 2)
        self.assertIn("give a number of 1 or more", done.stderr)

    def test_a_concourse_needs_the_password(self) -> None:
        done = ktest_mcp(
            "--inventory", "hosts.yaml", "--kubeconfig", "kubeconfig", "--concourse-url", "https://ci.example"
        )
        self.assertEqual(done.returncode, 2)
        self.assertIn("CONCOURSE_PASSWORD", done.stderr)
