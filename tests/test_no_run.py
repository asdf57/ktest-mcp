"""The hard rule of the owner: no tool reaches node.run(). ktest-api cannot judge an arbitrary command,
so an agent never gets one. This test fails if the tool code calls .run(), run_command or subprocess,
or holds a shell command."""

import ast
import inspect
import pathlib
import unittest

from ktest_mcp.tools.common import tool_names
from ktest_mcp.tools.probe import ProbeTools
from ktest_mcp.tools.read import ReadTools

SRC = pathlib.Path(__file__).parent.parent / "src" / "ktest_mcp"

# The texts that tell of a command that the tool code builds itself.
FORBIDDEN_TEXT = ("run_command", "subprocess", "sh -c", "shell")

TOOLS = SRC / "tools"

# The modules with tool code outside the package tools. server.py starts the MCP server (server.run,
# uvicorn.run): it holds no tool.
OTHER_MODULES = ("pages.py", "redact.py", "limits.py", "profiles.py")


def scanned_files() -> list[pathlib.Path]:
    """Each file with tool code: each file in the package tools, and the other modules.
    A new file in tools/ is in the scan automatically."""
    return sorted(TOOLS.rglob("*.py")) + [SRC / name for name in OTHER_MODULES]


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
        for path in scanned_files():
            name = str(path.relative_to(SRC))
            source = path.read_text(encoding="utf-8")
            self.assertEqual(run_calls(source), [], f"{name}: a call of run or an import of subprocess")
            for text in FORBIDDEN_TEXT:
                self.assertNotIn(text, source.lower(), f"{name}: {text!r}")

    def test_no_module_imports_subprocess(self) -> None:
        for path in sorted(SRC.rglob("*.py")):
            source = path.read_text(encoding="utf-8")
            self.assertNotIn("subprocess", source, str(path.relative_to(SRC)))
            self.assertNotIn("run_command", source, str(path.relative_to(SRC)))

    def test_each_tool_is_in_the_scanned_code(self) -> None:
        scanned = scanned_files()
        for cls in (ReadTools, ProbeTools):
            for name in tool_names(cls):
                path = pathlib.Path(inspect.getfile(getattr(cls, name))).resolve()
                self.assertIn(path, [p.resolve() for p in scanned], name)

    def test_the_scan_has_the_tool_files(self) -> None:
        names = [p.name for p in scanned_files()]
        for name in ("common.py", "rows.py", "read.py", "probe.py"):
            self.assertIn(name, names)

    def test_the_scan_finds_a_run(self) -> None:
        self.assertEqual(run_calls("node.run(['id'])\nimport subprocess\n"), [1, 2])


if __name__ == "__main__":
    unittest.main()
