"""The hard rule of the owner: no tool reaches node.run(). ktest-api cannot judge an arbitrary command,
so an agent never gets one. This test fails if the tool code calls .run(), run_command or subprocess,
or holds a shell command."""

import ast
import inspect
import pathlib
import unittest

from ktest_mcp.tools.probe import ProbeTools
from ktest_mcp.tools.read import ReadTools
from ktest_mcp.utils import tool_names

SRC = pathlib.Path(__file__).parent.parent / "src" / "ktest_mcp"

# The texts that tell of a command that the tool code builds itself.
FORBIDDEN_TEXT = ("run_command", "subprocess", "sh -c", "shell")

# The modules that may call run(): they start the server and hold no tool. The scan reads each other module
# of the package. A new module is in the scan automatically.
EXEMPT = {
    "server.py": "starts the HTTP server (uvicorn.run); its docstring says 'no shell'",
    "stdio.py": "starts the stdio server (anyio.run, low.run)",
}


def scanned_files() -> list[pathlib.Path]:
    """Each module of the package, except the EXEMPT modules."""
    return [p for p in sorted(SRC.rglob("*.py")) if str(p.relative_to(SRC)) not in EXEMPT]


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
        names = [str(p.relative_to(SRC)) for p in scanned_files()]
        for name in ("tools/read.py", "tools/probe.py", "utils.py", "rows.py", "logs.py", "pages.py"):
            self.assertIn(name, names)

    def test_each_exempt_module_exists_and_holds_no_toolset(self) -> None:
        for name in EXEMPT:
            source = (SRC / name).read_text(encoding="utf-8")
            self.assertNotIn("category: ClassVar", source, name)

    def test_the_scan_finds_a_run(self) -> None:
        self.assertEqual(run_calls("node.run(['id'])\nimport subprocess\n"), [1, 2])


if __name__ == "__main__":
    unittest.main()
