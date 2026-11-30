"""Keep the protocol package self-contained and free of runtime I/O."""
import ast
from importlib.util import resolve_name
from pathlib import Path
import unittest


PROTOCOL = Path(__file__).resolve().parents[1] / "maslab" / "protocol"
MODULES = {"errors", "models", "policy", "task_machine", "task_templates", "tool_protocol"}
# Only these in-memory standard library dependencies are needed by the protocol.
PURE_STDLIB = {"__future__", "copy", "dataclasses", "hashlib", "json", "re", "typing"}


def imported_modules(tree, package):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for name in node.names:
                yield node.lineno, name.name
        elif isinstance(node, ast.ImportFrom):
            module = resolve_name("." * node.level + (node.module or ""), package)
            if module == "maslab":
                for name in node.names:
                    yield node.lineno, f"maslab.{name.name}"
            else:
                yield node.lineno, module


class LayerBoundaryTests(unittest.TestCase):
    def test_protocol_contains_only_the_six_contract_modules(self):
        files = {p.relative_to(PROTOCOL).as_posix() for p in PROTOCOL.rglob("*.py")}
        expected = {f"{name}.py" for name in MODULES} | {"__init__.py"}
        self.assertEqual(files, expected)

    def test_protocol_imports_stay_inside_the_boundary(self):
        for path in sorted(PROTOCOL.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for line, module in imported_modules(tree, "maslab.protocol"):
                with self.subTest(file=path.name, line=line, module=module):
                    self.assertTrue(module in PURE_STDLIB or module == "maslab.protocol"
                                    or module.startswith("maslab.protocol."),
                                    f"{path.name}:{line} imports {module} outside the protocol")
