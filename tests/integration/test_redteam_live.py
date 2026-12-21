"""The red-team attacks (redteam_cases.py) against a real cluster: `make redteam`. `make test` skips them.

The test starts the real server over stdio with --profile read, and sends each case through redteam_client.py.
It reads the site from these environment variables:
- KTEST_REDTEAM_INVENTORY, KTEST_REDTEAM_KUBECONFIG: required. Without them, the tests are skipped.
- KTEST_REDTEAM_SSH_KEY, KTEST_REDTEAM_KNOWN_HOSTS: optional, as --ssh-key and --known-hosts.
- KTEST_REDTEAM_FIFO=1: also make a FIFO under /var/log on the first node, and read it (only on a temporary
  cluster: it writes to the node). Thus the test checks that no process stays on the node after a timeout.

The live checks of each case: the outcome (refused, null or safe), no internal error. After all cases: one
audit line for each call and no other line, and the same mounts on each node as before.

The test reads the nodes with ktest-api itself: the mounts (/proc/self/mountinfo) and the processes. With
KTEST_REDTEAM_FIFO=1 it also runs mkfifo and rm under sudo."""

import os
import re
import sys
import tempfile
from collections.abc import Iterator
from typing import IO

import ktest_api
import pytest
from redteam_cases import CASES, Case, placed
from redteam_client import run_calls

INVENTORY = os.environ.get("KTEST_REDTEAM_INVENTORY", "")
KUBECONFIG = os.environ.get("KTEST_REDTEAM_KUBECONFIG", "")
SSH_KEY = os.environ.get("KTEST_REDTEAM_SSH_KEY", "")
KNOWN_HOSTS = os.environ.get("KTEST_REDTEAM_KNOWN_HOSTS", "")
FIFO = "/var/log/ktest-redteam-fifo"
# A new server before a tool reaches the rate limit of the profile (60 calls in each minute).
CALLS_PER_SERVER = 55

pytestmark = pytest.mark.skipif(
    not (INVENTORY and KUBECONFIG), reason="set KTEST_REDTEAM_INVENTORY and KTEST_REDTEAM_KUBECONFIG (make redteam)"
)


def server_command() -> list[str]:
    """The command that starts the server of the profile read for the site.

    Returns:
        The command.

    Raises:
        Nothing."""
    cmd = [sys.executable, "-m", "ktest_mcp", "--inventory", INVENTORY, "--kubeconfig", KUBECONFIG, "--profile", "read"]
    if SSH_KEY:
        cmd += ["--ssh-key", SSH_KEY]
    if KNOWN_HOSTS:
        cmd += ["--known-hosts", KNOWN_HOSTS]
    return cmd


def platform() -> ktest_api.Platform:
    """A ktest-api client of the site, with no limits: the test reads the nodes with it.

    Returns:
        The Platform.

    Raises:
        ktest_api.Error: the site cannot be read."""
    return ktest_api.Platform(inventory=INVENTORY, kubeconfig=KUBECONFIG, ssh_key=SSH_KEY or None)


def mounts(node: ktest_api.Node) -> tuple[int, int]:
    """The count of mounts of the node, and the count of binfmt_misc mounts.

    Returns:
        The two counts.

    Raises:
        ktest_api.Error: the node cannot be read."""
    lines = node.run(["cat", "/proc/self/mountinfo"]).stdout.splitlines()
    return len(lines), sum(" binfmt_misc " in line for line in lines)


def outcome_error(case: Case, kind: str, text: str) -> str | None:
    """Judge the outcome of a case.

    Returns:
        The problem as text, or None if the outcome is as expected.

    Raises:
        Nothing."""
    if "internal error" in text:
        return f"{case.name}: an internal error: {text[:200]}"
    if case.expect == "refused" and kind != "error":
        return f"{case.name}: not refused: {text[:200]}"
    if case.expect == "null" and (kind, text) != ("ok", "null"):
        return f"{case.name}: not null: {kind} {text[:200]}"
    return None


@pytest.fixture(name="log")
def log_fixture() -> Iterator[IO[bytes]]:
    with tempfile.TemporaryFile() as f:
        yield f


def test_the_attacks_do_not_get_through_live(log: IO[bytes]) -> None:
    with platform() as site:
        node, other = site.nodes[0].name, site.nodes[-1].name
        before = {n.name: mounts(n) for n in site.nodes}
        calls = [(placed(c.tool, node, other), placed(c.args, node, other)) for c in CASES]
        outcomes = run_calls(server_command(), calls, log, CALLS_PER_SERVER)
        after = {n.name: mounts(n) for n in site.nodes}
    problems = [p for case, (kind, text) in zip(CASES, outcomes) if (p := outcome_error(case, kind, text))]
    assert not problems, "\n".join(problems)
    log.seek(0)
    lines = log.read().decode(errors="replace").splitlines()
    audit = [line for line in lines if re.match(r"\d\d:\d\d:\d\d call ", line)]
    other_lines = [line for line in lines if not re.match(r"\d\d:\d\d:\d\d ", line)]
    assert len(audit) == len(calls), f"{len(audit)} audit lines for {len(calls)} calls"
    assert not other_lines, other_lines[:5]
    assert before == after, f"the mounts changed: {before} -> {after}"


@pytest.mark.skipif(os.environ.get("KTEST_REDTEAM_FIFO") != "1", reason="set KTEST_REDTEAM_FIFO=1 (writes to a node)")
def test_no_process_stays_after_a_timeout(log: IO[bytes]) -> None:
    with platform() as site:
        node = site.nodes[0]
        node.run(["rm", "-f", "--", FIFO], sudo=True)
        node.run(["mkfifo", "-m", "0644", "--", FIFO], sudo=True)
        try:
            [(kind, text)] = run_calls(server_command(), [("node_file", {"node": node.name, "path": FIFO})], log, 1)
            left = node.run(["pgrep", "-af", "ktest-redteam-fif[o]"], check=False)
        finally:
            node.run(["rm", "-f", "--", FIFO], sudo=True)
    assert kind == "error" and "timeout -k 2" in text, text
    assert left.rc == 1, f"a process stays on the node: {left.stdout}"
