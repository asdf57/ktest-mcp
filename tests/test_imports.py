"""ktest-mcp uses only the public API of ktest-api: `import ktest_api` and `from ktest_api import X`.
X is a name of the package or a public module of it, never a name with a leading underscore."""

import ast
import pathlib
import unittest

SRC = pathlib.Path(__file__).parent.parent / "src" / "ktest_mcp"


def private_imports(source: str) -> list[str]:
    """The imports of ktest_api in source that are not public. Each one as text."""
    found: list[str] = []
    for n in ast.walk(ast.parse(source)):
        if isinstance(n, ast.Import):
            found += [f"import {a.name}" for a in n.names if a.name.startswith("ktest_api.")]
        elif isinstance(n, ast.ImportFrom) and (n.module or "").split(".")[0] == "ktest_api":
            if n.module != "ktest_api":
                found.append(f"from {n.module} import ...")
            found += [f"from ktest_api import {a.name}" for a in n.names if a.name.startswith("_")]
    return found


class PublicImportsTest(unittest.TestCase):
    def test_the_package_imports_only_public_names(self) -> None:
        files = sorted(SRC.rglob("*.py"))
        self.assertTrue(files)
        for path in files:
            with self.subTest(path=path.name):
                self.assertEqual(private_imports(path.read_text(encoding="utf-8")), [])

    def test_the_check_finds_private_imports(self) -> None:
        source = (
            "import ktest_api\n"
            "import ktest_api._ssh\n"
            "from ktest_api import Node, concourse, _values\n"
            "from ktest_api._values import Table\n"
            "from ktest_api.errors import Error\n"
        )
        self.assertEqual(
            private_imports(source),
            [
                "import ktest_api._ssh",
                "from ktest_api import _values",
                "from ktest_api._values import ...",
                "from ktest_api.errors import ...",
            ],
        )
