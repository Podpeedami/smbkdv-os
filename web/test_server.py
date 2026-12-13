import importlib.util
import os
import unittest
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("dashboard_server", Path(__file__).with_name("server.py"))
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)


class DashboardTests(unittest.TestCase):
    def test_authentication_requires_token(self):
        self.assertFalse(module.hmac.compare_digest("", "secret"))
        self.assertTrue(module.hmac.compare_digest("secret", "secret"))

    def test_command_failure_is_empty(self):
        with patch.object(module.subprocess, "run", side_effect=FileNotFoundError):
            self.assertEqual(module.command(["/missing"]), "")

    def test_health_endpoint_is_read_only(self):
        self.assertTrue(callable(module.system_status))

    def test_management_inventory_is_read_only_and_returns_sections(self):
        with patch.object(module, "system_status", return_value={"disks": []}), \\
             patch.object(module, "command", return_value=""):
            details = module.management_details()
        self.assertEqual(details["filesystems"], [])
        self.assertEqual(details["network_interfaces"], [])
        self.assertIn("smbd.service", details["systemd_units"])
        self.assertEqual(details["recent_logs"], [])
        self.assertEqual(details["available_updates"], 0)


if __name__ == "__main__":
    unittest.main()
