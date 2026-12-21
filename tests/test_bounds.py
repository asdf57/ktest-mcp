"""The size of each call: each call of ktest-api that can return much data gets its size parameter, and an
argument of the agent never goes over the Bounds of the profile.

- BoundKeywordTest reads each file in tools/ (as test_no_run.py does). It fails if a sized call has no
  size keyword: then the call would return all the data that the source has.
- HugeArgumentTest calls each bounded tool with the argument 10**9 against the fake site. The command or
  the query must carry the bound of the profile."""

import ast
import pathlib
import unittest
from typing import Any
from unittest import mock

from _fake import SiteTestCase

from ktest_mcp.profiles import PROFILES
from ktest_mcp.tools.common import ToolContext
from ktest_mcp.tools.read import ReadTools

SRC = pathlib.Path(__file__).parent.parent / "src" / "ktest_mcp"

# The methods of ktest-api that can return much data, and the keyword that bounds each.
SIZED = {
    "entries": "tail",
    "kernel_problems": "tail",
    "list": "limit",
    "pods": "limit",
    "nodes": "limit",
    "events": "limit",
    "workloads": "limit",
    "logs": "max_bytes",
    "file": "max_bytes",
    "build_log_lines": "max_bytes",
    "builds": "limit",
}

READ = PROFILES["read"]
HUGE = 10**9


def unbounded_calls(source: str) -> list[tuple[int, str]]:
    """The line and the method of each sized call without its size keyword. A call is direct
    (node.file(path, ...)) or through ask (ask(node.file, path, ...))."""
    found = []
    for n in ast.walk(ast.parse(source)):
        if not isinstance(n, ast.Call):
            continue
        target = n.func
        if isinstance(n.func, ast.Name) and n.func.id == "ask" and n.args:
            target = n.args[0]
        if isinstance(target, ast.Attribute) and target.attr in SIZED:
            if SIZED[target.attr] not in {k.arg for k in n.keywords}:
                found.append((n.lineno, target.attr))
    return found


def sized_calls(source: str) -> int:
    """The count of the sized calls in the source."""
    count = 0
    for n in ast.walk(ast.parse(source)):
        if isinstance(n, ast.Call):
            target = n.args[0] if isinstance(n.func, ast.Name) and n.func.id == "ask" and n.args else n.func
            count += isinstance(target, ast.Attribute) and target.attr in SIZED
    return count


class BoundKeywordTest(unittest.TestCase):
    def test_each_sized_call_has_its_size_keyword(self) -> None:
        for path in sorted((SRC / "tools").rglob("*.py")):
            source = path.read_text(encoding="utf-8")
            self.assertEqual(unbounded_calls(source), [], path.name)
        self.assertGreaterEqual(sized_calls((SRC / "tools" / "read.py").read_text(encoding="utf-8")), 10)

    def test_the_scan_finds_a_call_without_its_keyword(self) -> None:
        lines = [
            "ask(node.file, p)",
            "node.journal.entries(units=u)",
            "ask(k8s.pods, limit=3)",
            "ci.build_log_lines(max_bytes=1)",
        ]
        source = "\n".join(lines)
        self.assertEqual(unbounded_calls(source), [(1, "file"), (2, "entries")])


# The bounded tools against the fake site: the arguments with 10**9, and the words that the command or
# the query must have.
NODE_CASES: dict[str, tuple[dict[str, Any], list[str]]] = {
    "node_journal": ({"node": "w1", "tail": HUGE}, ["-n", str(READ.bounds.journal_entries)]),
    "node_kernel_problems": ({"node": "w1", "tail": HUGE}, ["-n", str(READ.bounds.journal_entries)]),
    "node_container_logs": (
        {"node": "w1", "container": "c1", "tail": HUGE},
        ["--tail", str(READ.bounds.log_lines), "--limit-bytes", str(READ.bounds.log_bytes + 1)],
    ),
    "node_file": ({"node": "w1", "path": "/etc/hosts"}, ["head", "-c", str(READ.bounds.file_bytes + 1)]),
    "node_resources": ({"node": "w1"}, ["head", "-c", str(READ.bounds.file_bytes + 1)]),
}
API_CASES: dict[str, tuple[dict[str, Any], str]] = {
    "k8s_list": ({"kind": "Pod", "namespace": "ns", "limit": HUGE}, f"limit={READ.bounds.list_items}"),
    "k8s_pods": ({"limit": HUGE}, f"limit={READ.bounds.list_items}"),
    "k8s_nodes": ({"limit": HUGE}, f"limit={READ.bounds.list_items}"),
    "k8s_events": ({"limit": HUGE}, f"limit={READ.bounds.list_items}"),
    "k8s_top_nodes": ({}, f"limit={READ.bounds.list_items}"),
    "k8s_workloads": ({"kind": "Deployment", "limit": HUGE}, f"limit={READ.bounds.list_items}"),
    "k8s_top_pods": ({"limit": HUGE}, f"limit={READ.bounds.list_items}"),
    "k8s_logs": (
        {"namespace": "ns", "pod": "p", "tail": HUGE},
        f"tailLines={READ.bounds.log_lines}&limitBytes={READ.bounds.log_bytes + 1}",
    ),
}


def contains(words: list[str], part: list[str]) -> bool:
    """True if part is in words as a run of words."""
    return any(words[i : i + len(part)] == part for i in range(len(words) - len(part) + 1))


class HugeArgumentTest(SiteTestCase):
    def test_a_huge_argument_gets_the_bound(self) -> None:
        read = ReadTools(ToolContext(self.t, READ, None))
        for name, (args, part) in NODE_CASES.items():
            with self.subTest(tool=name):
                self.log.write_text("")
                getattr(read, name)(**dict(args))
                self.assertTrue(any(contains(argv, part) for argv in self.remote_argv()), self.remote_argv())
        for name, (args, query) in API_CASES.items():
            with self.subTest(tool=name):
                self.api.calls.clear()
                getattr(read, name)(**dict(args))
                self.assertTrue(any(query in path for _, path in self.api_calls()), self.api_calls())

    def test_a_huge_argument_gets_the_bound_in_the_tool(self) -> None:
        api = mock.Mock()
        ci = mock.Mock()
        ci.build_log_lines.return_value.__iter__ = lambda _: iter([f"line {i}" for i in range(500)])
        ci.build_log_lines.return_value.truncated = False
        out = ReadTools(ToolContext(api, READ, ci)).ci_build_log("p", "j", build_number=1, tail=HUGE)
        assert out is not None
        self.assertEqual((len(out["text"].splitlines()), out["tail"]), (READ.bounds.log_lines, READ.bounds.log_lines))
        self.assertEqual(ci.build_log_lines.call_args.kwargs["max_bytes"], READ.bounds.ci_log_bytes)


if __name__ == "__main__":
    unittest.main()
