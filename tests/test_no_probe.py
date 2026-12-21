"""The rules of the probe tools. A probe sends test packets: only the profile diagnose has it.

- No module of the package sends a probe or a DNS query, except the EXEMPT modules: the profile read
  has no probe. A new module is in the check automatically.
- Each run() in tools/probe.py is the run() of a probe: x.probe(...).run. No other command runs there."""

import ast
import pathlib
import unittest

from ktest_mcp.tools import probe
from ktest_mcp.tools.probe import ProbeTools
from ktest_mcp.utils import tool_names

SRC = pathlib.Path(__file__).parent.parent / "src" / "ktest_mcp"
TOOLS = SRC / "tools"

# The modules that may name a probe. Each other module of the package is checked.
EXEMPT = {
    "tools/probe.py": "the probe toolset: each run() in it must be the run() of a probe (checked below)",
    "profiles.py": "puts ProbeTools in the profile diagnose",
    "server.py": "holds the names of the probe tools, for the locks of the nodes",
}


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
    def test_no_module_but_the_exempt_ones_sends_a_probe(self) -> None:
        paths = [p for p in sorted(SRC.rglob("*.py")) if str(p.relative_to(SRC)) not in EXEMPT]
        self.assertIn("tools/read.py", [str(p.relative_to(SRC)) for p in paths])
        for path in paths:
            source = path.read_text(encoding="utf-8")
            self.assertEqual(probe_uses(source), [], str(path.relative_to(SRC)))

    def test_each_exempt_module_exists(self) -> None:
        for name in EXEMPT:
            self.assertTrue((SRC / name).is_file(), name)

    def test_probe_py_runs_only_probes(self) -> None:
        source = (TOOLS / "probe.py").read_text(encoding="utf-8")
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
