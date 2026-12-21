"""The contract of the toolsets (tools/). A toolset is a class whose public methods are tools.

- Each module in tools/ (except __init__.py) holds only one toolset: no other public function, class or value.
- Each toolset has category and read_only, and its constructor takes a ToolContext.
- Each toolset is in a profile: a toolset that no profile has is dead code.
- Each toolset of a profile is in tools/."""

import ast
import importlib
import inspect
import pathlib
import unittest

from ktest_mcp.profiles import PROFILES
from ktest_mcp.tools import ToolContext
from ktest_mcp.utils import tool_names

TOOLS = pathlib.Path(__file__).parent.parent / "src" / "ktest_mcp" / "tools"


def toolsets() -> list[type]:
    """Each class in tools/ with the attribute category: the toolsets."""
    found = []
    for path in sorted(p for p in TOOLS.glob("*.py") if p.name != "__init__.py"):
        module = importlib.import_module(f"ktest_mcp.tools.{path.stem}")
        for _, cls in inspect.getmembers(module, inspect.isclass):
            if cls.__module__ == module.__name__ and "category" in vars(cls):
                found.append(cls)
    return found


def public_names(path: pathlib.Path) -> list[str]:
    """The public names that a module defines at its top level: functions, classes and values."""
    names = []
    for n in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(n, (ast.FunctionDef, ast.ClassDef)):
            names.append(n.name)
        elif isinstance(n, ast.Assign):
            names += [t.id for t in n.targets if isinstance(t, ast.Name)]
        elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
            names.append(n.target.id)
    return [x for x in names if not x.startswith("_")]


class ToolsetTest(unittest.TestCase):
    def test_each_module_in_tools_holds_only_its_toolset(self) -> None:
        for path in sorted(p for p in TOOLS.glob("*.py") if p.name != "__init__.py"):
            names = public_names(path)
            self.assertEqual(len(names), 1, f"{path.name}: {names}")
            module = importlib.import_module(f"ktest_mcp.tools.{path.stem}")
            self.assertIn("category", vars(getattr(module, names[0])), path.name)

    def test_each_toolset_has_the_contract(self) -> None:
        found = toolsets()
        self.assertGreaterEqual(len(found), 2)
        for cls in found:
            self.assertIsInstance(vars(cls)["category"], str, cls.__name__)
            self.assertIsInstance(vars(cls)["read_only"], bool, cls.__name__)
            params = list(inspect.signature(cls.__init__).parameters)
            self.assertEqual(params, ["self", "ctx"], cls.__name__)
            self.assertIs(inspect.signature(cls.__init__).parameters["ctx"].annotation, ToolContext)

    def test_the_tool_names_are_only_methods(self) -> None:
        for cls in toolsets():
            names = tool_names(cls)
            self.assertNotIn("category", names, cls.__name__)
            self.assertNotIn("read_only", names, cls.__name__)
            self.assertTrue(all(callable(vars(cls)[n]) for n in names), cls.__name__)

    def test_the_categories_are_unique(self) -> None:
        categories = [vars(cls)["category"] for cls in toolsets()]
        self.assertEqual(len(categories), len(set(categories)))

    def test_each_toolset_is_in_a_profile(self) -> None:
        used = {cls for p in PROFILES.values() for cls in p.tools}
        for cls in toolsets():
            self.assertIn(cls, used, f"{cls.__name__}: no profile has it")

    def test_each_toolset_of_a_profile_is_in_tools(self) -> None:
        found = toolsets()
        for name, p in PROFILES.items():
            for cls in p.tools:
                self.assertIn(cls, found, f"{name}: {cls.__name__} is not a toolset in tools/")


if __name__ == "__main__":
    unittest.main()
