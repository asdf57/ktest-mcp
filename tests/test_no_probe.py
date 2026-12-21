"""The rules of the probe tools. A probe sends test packets: only the profile diagnose has it.

- No method of ReadTools sends a probe or a DNS query: the profile read has no probe.
- Each run() in probe.py is the run() of a probe: x.probe(...).run. No other command runs there."""

import ast
import inspect
import pathlib
import textwrap
import unittest

from ktest_mcp import probe
from ktest_mcp.probe import ProbeTools
from ktest_mcp.tools import ReadTools, tool_names

SRC = pathlib.Path(__file__).parent.parent / "src" / "ktest_mcp"


def probe_uses(source: str) -> list[int]:
    """The line of each use of a probe: an attribute probe, dns or Target, or the name net or ProbeTools."""
    found = []
    for n in ast.walk(ast.parse(source)):
        if isinstance(n, ast.Attribute) and n.attr in ("probe", "dns", "Target"):
            found.append(n.lineno)
        elif isinstance(n, ast.Name) and n.id in ("net", "ProbeTools"):
            found.append(n.lineno)
    return sorted(found)


def runs_that_are_not_probes(source: str) -> list[int]:
    """The line of each attribute run whose object is not the result of a call of probe()."""
    found = []
    for n in ast.walk(ast.parse(source)):
        if isinstance(n, ast.Attribute) and n.attr == "run":
            value = n.value
            of_probe = (
                isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute) and value.func.attr == "probe"
            )
            if not of_probe:
                found.append(n.lineno)
    return sorted(found)


class NoProbeTest(unittest.TestCase):
    def test_no_read_tool_sends_a_probe(self) -> None:
        source = textwrap.dedent(inspect.getsource(ReadTools))
        self.assertEqual(probe_uses(source), [])

    def test_probe_py_runs_only_probes(self) -> None:
        source = (SRC / "probe.py").read_text(encoding="utf-8")
        self.assertEqual(runs_that_are_not_probes(source), [])
        self.assertGreater(
            len([n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Attribute) and n.attr == "run"]), 0
        )

    def test_each_probe_tool_is_in_probe_py(self) -> None:
        for name in tool_names(ProbeTools):
            self.assertEqual(getattr(ProbeTools, name).__module__, probe.__name__, name)

    def test_the_checks_find_a_probe_and_a_run(self) -> None:
        self.assertEqual(probe_uses("def f(n):\n    return n.netns.probe('x')\n"), [2])
        self.assertEqual(probe_uses("def f(n):\n    return n.netns.dns('x')\n"), [2])
        self.assertEqual(runs_that_are_not_probes("a.probe(b).run()\nnode.run(['id'])\n"), [2])


if __name__ == "__main__":
    unittest.main()
