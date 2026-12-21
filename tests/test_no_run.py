"""The hard rule of the owner: no tool reaches node.run(). ktest-api cannot judge an arbitrary command,
so an agent never gets one. This test fails if the tool code calls .run(), run_command or subprocess,
or holds a shell command."""

import ast
import pathlib
import unittest

from ktest_mcp import tools
from ktest_mcp.probe import ProbeTools
from ktest_mcp.tools import ReadTools, tool_names

SRC = pathlib.Path(__file__).parent.parent / "src" / "ktest_mcp"

# The texts that tell of a command that the tool code builds itself.
FORBIDDEN_TEXT = ("run_command", "subprocess", "sh -c", "shell")

# The modules with tool code. server.py starts the MCP server (server.run, uvicorn.run): it holds no
# tool.
TOOL_MODULES = ("tools.py", "probe.py", "pages.py", "redact.py", "limits.py", "profiles.py")


def run_calls(source: str) -> list[int]:
    """The line of each call of a method or a function named run, or of an import of subprocess."""
    found = []
    for n in ast.walk(ast.parse(source)):
        if isinstance(n, ast.Call):
            fn = n.func
            name = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn, ast.Name) else ""
            if name in ("run", "run_command"):
                found.append(n.lineno)
        elif isinstance(n, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in n.names] + [getattr(n, "module", None) or ""]
            if any(x.split(".")[0] == "subprocess" for x in names):
                found.append(n.lineno)
    return sorted(found)


class NoRunTest(unittest.TestCase):
    def test_no_tool_code_runs_a_command(self) -> None:
        for name in TOOL_MODULES:
            source = (SRC / name).read_text(encoding="utf-8")
            self.assertEqual(run_calls(source), [], f"{name}: a call of run or an import of subprocess")
            for text in FORBIDDEN_TEXT:
                self.assertNotIn(text, source.lower(), f"{name}: {text!r}")

    def test_no_module_imports_subprocess(self) -> None:
        for path in sorted(SRC.glob("*.py")):
            source = path.read_text(encoding="utf-8")
            self.assertNotIn("subprocess", source, path.name)
            self.assertNotIn("run_command", source, path.name)

    def test_each_tool_is_in_the_scanned_code(self) -> None:
        for name in tool_names(ReadTools):
            self.assertEqual(getattr(ReadTools, name).__module__, tools.__name__, name)
        for name in tool_names(ProbeTools):
            self.assertIn(getattr(ProbeTools, name).__module__.split(".")[-1] + ".py", TOOL_MODULES, name)

    def test_the_scan_finds_a_run(self) -> None:
        self.assertEqual(run_calls("node.run(['id'])\nimport subprocess\n"), [1, 2])


if __name__ == "__main__":
    unittest.main()
