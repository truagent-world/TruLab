"""Exercise peer authentication and the installed helpers without package imports."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from maslab.platform.runtime import environment, tools_socket
from maslab.protocol import tool_protocol
from maslab.runtime import environment as legacy_environment, tools as legacy_tools


class ToolTransportTests(unittest.TestCase):
    def test_legacy_aliases_and_request_contract(self):
        self.assertIs(legacy_tools, tools_socket)
        self.assertIs(legacy_environment, environment)
        self.assertEqual(legacy_tools.LIMIT, tool_protocol.LIMIT)
        for request in ({"action": "channels", "actor": "root"}, {"action": "unknown"}, []):
            with self.subTest(request=request), self.assertRaises(ValueError):
                tool_protocol.validate_request(request)

    def test_isolated_source_and_installed_clients_use_the_same_wire_contract(self):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            installed = root / "tools.py"
            admin = root / "env_admin.py"
            contract = root / "tool_protocol.py"
            shutil.copyfile(environment.TOOLS_SOURCE, installed)
            shutil.copyfile(environment.HELPER_SOURCE, admin)
            shutil.copyfile(environment.PROTOCOL_SOURCE, contract)
            sock = root / "tools.sock"
            server = tools_socket.TaskServer(sock, lambda uid: uid, lambda uid, request: [uid, request])
            try:
                for client in (installed, environment.TOOLS_SOURCE, repo / "maslab/runtime/tools.py"):
                    with self.subTest(client=client):
                        run = subprocess.run([sys.executable, "-I", str(client), str(sock), "channels"],
                                             cwd=root, capture_output=True, text=True, timeout=10, check=True)
                        self.assertEqual(json.loads(run.stdout), {"ok": True, "result": [os.getuid(), {"action": "channels"}]})
            finally:
                server.close()
            for script in (admin, environment.HELPER_SOURCE, repo / "maslab/runtime/env_admin.py"):
                with self.subTest(script=script):
                    run = subprocess.run([sys.executable, "-I", str(script)], cwd=root, capture_output=True,
                                         text=True, timeout=10)
                    self.assertNotEqual(run.returncode, 0)
                    self.assertIn("缺少子命令", run.stderr)
            with (patch.object(environment, "TOOLS_HELPER", installed),
                  patch.object(environment, "HELPER", admin),
                  patch.object(environment, "PROTOCOL_HELPER", contract)):
                self.assertTrue(environment._helper_current())
                contract.write_text("stale contract")
                self.assertFalse(environment._helper_current())
