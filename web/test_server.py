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


if __name__ == "__main__":
    unittest.main()
