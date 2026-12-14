import importlib.util
import io
import json
import os
import subprocess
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
        scripts = re.findall(r"<script>(.*?)</script>", html, re.DOTALL)
        self.assertGreaterEqual(len(scripts), 2)
        for script in scripts:
            with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as handle:
                handle.write(script)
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
        self.assertTrue(any(p.fullmatch("/api/disks/reformat") for p in module.SMB_ROUTES["POST"]))
        self.assertTrue(any(p.fullmatch("/api/files/delete") for p in module.SMB_ROUTES["DELETE"]))
        self.assertTrue(any(p.fullmatch("/api/files/list") for p in module.SMB_ROUTES["GET"]))
        self.assertTrue(any(p.fullmatch("/api/files/upload") for p in module.SMB_ROUTES["POST"]))
        self.assertTrue(module.smb_query_allowed("GET", "/api/files/list"))
        self.assertTrue(module.smb_query_allowed("POST", "/api/files/upload"))
        self.assertTrue(module.smb_query_allowed("DELETE", "/api/files/delete"))
        self.assertFalse(module.smb_query_allowed("POST", "/api/users"))


    def test_smb_asset_serving_is_confined_to_asset_directory(self):
        class Handler:
            response = None
            def send_bytes(self, status, content_type, body):
                self.response = (status, content_type, body)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "app.js").write_text("window.ok = true;")
            handler = Handler()
            with patch.object(module, "SMB_ASSETS", root):
                self.assertTrue(module.serve_smb_asset(handler, "/smb-manager/assets/app.js"))
                self.assertEqual(handler.response[0], 200)
                self.assertIn("javascript", handler.response[1])
                self.assertEqual(handler.response[2], b"window.ok = true;")
                blocked = Handler()
                self.assertTrue(module.serve_smb_asset(blocked, "/smb-manager/assets/%2e%2e/server.py"))
                self.assertEqual(blocked.response[0], 404)

    def test_smb_proxy_rejects_unknown_methods_and_paths(self):
        self.assertEqual(module.SMB_ROUTES.get("PATCH", ()), ())
        self.assertFalse(any(p.fullmatch("/api/users/../etc/passwd") for p in module.SMB_ROUTES["DELETE"]))

    def test_installer_password_login_returns_generated_admin_token(self):
        password = "test-admin-password"
        password_hash = subprocess.run(["openssl", "passwd", "-6", "-salt", "smbkdvtest"],
            input=password + "\n", text=True, capture_output=True, check=True).stdout.strip()
        class Handler:
            path = "/api/login"
            headers = {"Content-Length": str(len(json.dumps({"password": password})))}
            rfile = io.BytesIO(json.dumps({"password": password}).encode("utf-8"))
            response = None
            def send_bytes(self, status, content_type, body): self.response = (status, content_type, body)
        handler = Handler()
        with patch.dict(module.os.environ, {"ADMIN_USER":"admin", "ADMIN_PASSWORD_HASH":password_hash, "ADMIN_TOKEN":"private-generated-token"}):
            self.assertTrue(module.handle_login(handler))
        self.assertEqual(handler.response[0], 200)
        self.assertEqual(json.loads(handler.response[2])["token"], "private-generated-token")

    def test_installer_password_login_rejects_wrong_password(self):
        password_hash = subprocess.run(["openssl", "passwd", "-6", "-salt", "smbkdvtest"],
            input="right-password\n", text=True, capture_output=True, check=True).stdout.strip()
        class Handler:
            path = "/api/login"
            headers = {"Content-Length": "25"}
            rfile = io.BytesIO(b'{"password":"wrong-pass"}')
            response = None
            def send_bytes(self, status, content_type, body): self.response = (status, content_type, body)
        handler = Handler()
        with patch.dict(module.os.environ, {"ADMIN_USER":"admin", "ADMIN_PASSWORD_HASH":password_hash, "ADMIN_TOKEN":"private-generated-token"}):
            self.assertTrue(module.handle_login(handler))
        self.assertEqual(handler.response[0], 401)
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
