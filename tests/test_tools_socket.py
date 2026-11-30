"""The agent-facing tools CLI must also work under isolated Python outside the checkout."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from maslab.protocol import tool_protocol
from maslab.runtime import environment, tools


class ToolProtocolTests(unittest.TestCase):
    def test_isolated_clients_and_server_use_the_same_fields_and_limits(self):
        self.assertEqual((tools.LIMIT, tools.WORLD_REPLY_LIMIT),
                         (tool_protocol.LIMIT, tool_protocol.WORLD_REPLY_LIMIT))
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            installed = root / "tools.py"
            shutil.copyfile(environment.TOOLS_SOURCE, installed)
            shutil.copyfile(environment.PROTOCOL_SOURCE, root / "tool_protocol.py")
            sock = root / "tools.sock"
            server = tools.TaskServer(sock, lambda uid: uid, lambda uid, request: [uid, request])
            try:
                for client in (environment.TOOLS_SOURCE, installed):
                    with self.subTest(client=client):
                        run = subprocess.run([sys.executable, "-I", str(client), str(sock), "channels"],
                                             cwd=root, capture_output=True, text=True, timeout=10, check=True)
                        self.assertEqual(json.loads(run.stdout),
                                         {"ok": True, "result": [os.getuid(), {"action": "channels"}]})
                forged = tools.request(sock, {"action": "channels", "actor": "owner"})
                self.assertFalse(forged["ok"])
                self.assertIn("UID", forged["error"])
            finally:
                server.close()

    def test_helper_currency_includes_the_installed_protocol_file(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            admin, cli, contract = (root / name for name in ("env_admin.py", "tools.py", "tool_protocol.py"))
            shutil.copyfile(environment.HELPER_SOURCE, admin)
            shutil.copyfile(environment.TOOLS_SOURCE, cli)
            with (patch.object(environment, "TOOLS_HELPER", cli), patch.object(environment, "HELPER", admin),
                  patch.object(environment, "PROTOCOL_HELPER", contract)):
                self.assertFalse(environment._helper_current())
                shutil.copyfile(environment.PROTOCOL_SOURCE, contract)
                self.assertTrue(environment._helper_current())
                contract.write_text("stale contract")
                self.assertFalse(environment._helper_current())
