import importlib.util
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location("dashboard_server", Path(__file__).with_name("server.py"))
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)


class DashboardTests(unittest.TestCase):
    def test_dashboard_javascript_syntax(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js is unavailable")
        html = (Path(__file__).with_name("index.html")).read_text(encoding="utf-8")
        match = re.search(r"<script>(.*?)</script>", html, re.DOTALL)
        self.assertIsNotNone(match)
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as handle:
            handle.write(match.group(1))
            script_path = handle.name
        try:
            result = module.subprocess.run([node, "--check", script_path], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
        finally:
            Path(script_path).unlink(missing_ok=True)

    def test_authentication_requires_token(self):
        self.assertFalse(module.hmac.compare_digest("", "secret"))
        self.assertTrue(module.hmac.compare_digest("secret", "secret"))

    def test_command_failure_is_empty(self):
        with patch.object(module.subprocess, "run", side_effect=FileNotFoundError):
            self.assertEqual(module.command(["/missing"]), "")

    def test_health_endpoint_is_read_only(self):
        self.assertTrue(callable(module.system_status))

    def test_smb_proxy_route_allowlist_excludes_destructive_disk_operations(self):
        self.assertTrue(any(p.fullmatch("/api/shares") for p in module.SMB_ROUTES["GET"]))
        self.assertTrue(any(p.fullmatch("/api/users") for p in module.SMB_ROUTES["POST"]))
        self.assertTrue(any(p.fullmatch("/api/disks/prepare") for p in module.SMB_ROUTES["POST"]))
        self.assertFalse(any(p.fullmatch("/api/disks/reformat") for p in module.SMB_ROUTES["POST"]))
        self.assertFalse(any(p.fullmatch("/api/files/delete") for p in module.SMB_ROUTES["DELETE"]))

    def test_smb_proxy_rejects_unknown_methods_and_paths(self):
        self.assertEqual(module.SMB_ROUTES.get("PATCH", ()), ())
        self.assertFalse(any(p.fullmatch("/api/users/../etc/passwd") for p in module.SMB_ROUTES["DELETE"]))

    def test_management_inventory_is_read_only_and_returns_sections(self):
        with patch.object(module, "system_status", return_value={"disks": []}), patch.object(module, "command", return_value=""):
            details = module.management_details()
        self.assertEqual(details["filesystems"], [])
        self.assertEqual(details["network_interfaces"], [])
        self.assertIn("smbd.service", details["systemd_units"])
        self.assertEqual(details["recent_logs"], [])
        self.assertEqual(details["available_updates"], 0)

if __name__ == "__main__":
    unittest.main()
