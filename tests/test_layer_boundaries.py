"""Keep declarative contracts independent of platform services and OS transports."""
import ast
from importlib.util import resolve_name
from pathlib import Path
import unittest


REPO = Path(__file__).resolve().parents[1]
PROTOCOL = REPO / "maslab/protocol"
FORBIDDEN = (
    "maslab.platform", "maslab.app", "maslab.runtime", "maslab.raft", "maslab.analysis",
    "sqlite3", "subprocess", "socket", "urllib", "fcntl", "pwd", "zipfile",
)


def imports_in(source, package):
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            origin = resolve_name("." * node.level + (node.module or ""), package)
            yield origin
            for alias in node.names:
                yield f"{origin}.{alias.name}"


class LayerBoundaryTests(unittest.TestCase):
    def test_protocol_has_no_execution_dependencies(self):
        paths = sorted(PROTOCOL.rglob("*.py"))
        self.assertTrue(paths)
        for path in paths:
            package = ".".join(path.parent.relative_to(REPO).parts)
            for name in imports_in(path.read_text(encoding="utf-8"), package):
                with self.subTest(module=path.relative_to(REPO), dependency=name):
                    self.assertFalse(any(name == prefix or name.startswith(prefix + ".") for prefix in FORBIDDEN))

    def test_scanner_recognizes_indirect_and_relative_import_spellings(self):
        source = "from maslab import platform as p\nfrom ..runtime import environment\nimport urllib.parse as url"
        names = set(imports_in(source, "maslab.protocol"))
        self.assertTrue({"maslab.platform", "maslab.runtime.environment", "urllib.parse"} <= names)

    def test_legacy_paths_share_the_canonical_types(self):
        from maslab.app.registry import RegistryError as legacy_registry_error
        from maslab.app.world_mounts import ReadOnlyMcpMount as legacy_mount, WorldError as legacy_world_error
        from maslab.app.world_tools import WorldGateway as legacy_gateway
        from maslab.platform.tools.world_gateway import WorldGateway
        from maslab.platform.tools.world_mounts import ReadOnlyMcpMount
        from maslab.protocol.errors import RegistryError, WorldError

        self.assertIs(legacy_registry_error, RegistryError)
        self.assertIs(legacy_world_error, WorldError)
        self.assertIs(legacy_mount, ReadOnlyMcpMount)
        self.assertIs(legacy_gateway, WorldGateway)
