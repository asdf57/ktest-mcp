"""The rules of sudo. A read as root: only the profile privileged-read has it.

- No module of the package passes sudo= with a value other than the constant False to a call, except the
  EXEMPT modules. A new module is in the check automatically.
- The profiles read and diagnose do not have PrivilegedReadTools, and remove the secrets (filters/)."""

import ast
import pathlib
import unittest

from ktest_mcp.filters import files, k8s
from ktest_mcp.profiles import PROFILES
from ktest_mcp.tools.privileged_read import PrivilegedReadTools

SRC = pathlib.Path(__file__).parents[2] / "src" / "ktest_mcp"

# The modules that may pass sudo=True. Each other module of the package is checked.
EXEMPT = {
    "tools/privileged_read.py": "the privileged read toolset: node_file_sudo reads a file as root",
}


def sudo_calls(source: str) -> list[int]:
    """The line of each call with the keyword sudo whose value is not the constant False."""
    found = []
    for n in ast.walk(ast.parse(source)):
        if not isinstance(n, ast.Call):
            continue
        for k in n.keywords:
            if k.arg == "sudo" and not (isinstance(k.value, ast.Constant) and k.value.value is False):
                found.append(n.lineno)
    return sorted(found)


class NoSudoTest(unittest.TestCase):
    def test_no_module_but_the_exempt_ones_passes_sudo(self) -> None:
        paths = [p for p in sorted(SRC.rglob("*.py")) if str(p.relative_to(SRC)) not in EXEMPT]
        self.assertIn("tools/read.py", [str(p.relative_to(SRC)) for p in paths])
        for path in paths:
            source = path.read_text(encoding="utf-8")
            self.assertEqual(sudo_calls(source), [], str(path.relative_to(SRC)))

    def test_each_exempt_module_exists(self) -> None:
        for name in EXEMPT:
            self.assertTrue((SRC / name).is_file(), name)

    def test_the_exempt_module_passes_sudo(self) -> None:
        source = (SRC / "tools/privileged_read.py").read_text(encoding="utf-8")
        self.assertGreater(len(sudo_calls(source)), 0)

    def test_read_and_diagnose_have_no_privileged_read(self) -> None:
        for name in ("read", "diagnose"):
            self.assertNotIn(PrivilegedReadTools, PROFILES[name].tools, name)
            self.assertIn(k8s.FILTER_SECRETS, PROFILES[name].filters, name)
            self.assertIn(files.FILTER_SECRETS, PROFILES[name].filters, name)

    def test_the_check_finds_sudo(self) -> None:
        self.assertEqual(sudo_calls("ask(n.file, p, sudo=True)\n"), [1])
        self.assertEqual(sudo_calls("n.file(p, sudo=x)\n"), [1])
        self.assertEqual(sudo_calls("n.file(p, sudo=1)\n"), [1])
        self.assertEqual(sudo_calls("n.file(p, sudo=False)\n"), [])
        self.assertEqual(sudo_calls("n.file(p, max_bytes=1)\n"), [])


if __name__ == "__main__":
    unittest.main()
