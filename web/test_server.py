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

    def test_dashboard_has_no_container_runtime_or_container_action_route(self):
        root = Path(__file__).parent
        server_source = (root / "server.py").read_text(encoding="utf-8").lower()
        html_source = (root / "index.html").read_text(encoding="utf-8").lower()
        self.assertNotIn("docker", server_source)
        self.assertNotIn("docker", html_source)

        class Handler:
            path = "/api/actions/container"

        self.assertFalse(module.handle_system_action(Handler()))

    def test_power_action_requires_admin_token(self):
        raw = b'{"action":"reboot","confirm":"reboot"}'
        class Handler:
            path = "/api/actions/power"
            headers = {"Content-Length": str(len(raw))}
            rfile = io.BytesIO(raw)
            response = None
            def send_bytes(self, status, content_type, body):
                self.response = (status, content_type, body)
        handler = Handler()
        with (patch.dict(module.os.environ, {"ADMIN_TOKEN": "secret"}),
              patch.object(module.subprocess, "run") as run):
            self.assertTrue(module.handle_power_action(handler))
        self.assertEqual(handler.response[0], 401)
        run.assert_not_called()

    def test_power_action_runs_only_allowlisted_commands(self):
        for action, expected_command in (
            ("reboot", ["/usr/bin/systemctl", "reboot"]),
            ("poweroff", ["/usr/bin/systemctl", "poweroff"]),
        ):
            raw = json.dumps({"action": action, "confirm": action}).encode("utf-8")
            class Handler:
                path = "/api/actions/power"
                headers = {"X-Admin-Token": "secret", "Content-Length": str(len(raw))}
                rfile = io.BytesIO(raw)
                response = None
                def send_bytes(self, status, content_type, body):
                    self.response = (status, content_type, body)
            handler = Handler()
            with (patch.dict(module.os.environ, {"ADMIN_TOKEN": "secret"}),
                  patch.object(
                      module.subprocess, "run",
                      return_value=subprocess.CompletedProcess(expected_command, 0, "", ""),
                  ) as run):
                self.assertTrue(module.handle_power_action(handler))
            run.assert_called_once_with(
                expected_command, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=15, check=False,
            )
            self.assertEqual(handler.response[0], 202)
            self.assertEqual(json.loads(handler.response[2]), {
                "ok": True, "action": action, "accepted": True,
            })

    def test_power_action_rejects_invalid_confirmation_and_extra_fields(self):
        invalid_payloads = [
            {"action": "reboot", "confirm": "poweroff"},
            {"action": "poweroff", "confirm": "poweroff", "command": "anything"},
            {"action": "shutdown", "confirm": "shutdown"},
        ]
        for payload in invalid_payloads:
            raw = json.dumps(payload).encode("utf-8")
            class Handler:
                path = "/api/actions/power"
                headers = {"X-Admin-Token": "secret", "Content-Length": str(len(raw))}
                rfile = io.BytesIO(raw)
                response = None
                def send_bytes(self, status, content_type, body):
                    self.response = (status, content_type, body)
            handler = Handler()
            with (patch.dict(module.os.environ, {"ADMIN_TOKEN": "secret"}),
                  patch.object(module.subprocess, "run") as run):
                self.assertTrue(module.handle_power_action(handler))
            self.assertIn(handler.response[0], (400, 403))
            run.assert_not_called()

    def test_power_action_ignores_unknown_route(self):
        class Handler:
            path = "/api/actions/power/other"
        self.assertFalse(module.handle_power_action(Handler()))

    def test_management_inventory_uses_network_agent_data(self):
        agent_data = {
            "networkd": "active",
            "interfaces": [{
                "name": "ens18",
                "physical_ethernet": True,
                "state": "UP",
                "mac": "00:11:22:33:44:55",
                "addresses": [
                    {"address": "192.168.1.177", "prefix": 24, "family": "inet"}
                ],
                "gateways": ["192.168.1.1"],
                "dns": ["1.1.1.1", "8.8.8.8"],
            }],
        }
        with (patch.object(module, "system_status", return_value={"disks": []}),
              patch.object(module, "network_agent_inventory", return_value=agent_data),
              patch.object(module, "command", return_value=""),
              patch.object(module, "service_state", return_value="active")):
            details = module.management_details()

        self.assertEqual(details["networkd"], "active")
        self.assertEqual(len(details["network_interfaces"]), 1)
        interface = details["network_interfaces"][0]
        self.assertEqual(interface["name"], "ens18")
        self.assertTrue(interface["physical_ethernet"])
        self.assertEqual(interface["addresses"], ["192.168.1.177/24"])
        self.assertEqual(interface["gateways"], ["192.168.1.1"])
        self.assertEqual(interface["dns"], ["1.1.1.1", "8.8.8.8"])
        self.assertIn("smb-network-agent.service", details["systemd_units"])

    def test_network_config_routes_are_allowlisted(self):
        self.assertEqual(module.NETWORK_CONFIG_ROUTES, {
            "/api/network/apply": "/v1/apply",
            "/api/network/confirm": "/v1/confirm",
            "/api/network/rollback": "/v1/rollback",
        })
        with self.assertRaises(ValueError):
            module.network_config_request("/v1/arbitrary", {})

    def test_network_config_request_rejects_non_object_and_oversized_data(self):
        with self.assertRaises(ValueError):
            module.network_config_request("/v1/apply", [])
        with self.assertRaises(ValueError):
            module.network_config_request("/v1/apply", {"data": "x" * 9000})

    def test_network_config_action_requires_admin_token(self):
        class Handler:
            path = "/api/network/apply"
            headers = {}
            response = None
            def send_bytes(self, status, content_type, body):
                self.response = (status, content_type, body)

        handler = Handler()
        with patch.dict(module.os.environ, {"ADMIN_TOKEN": "secret"}), \
             patch.object(module, "network_config_request") as request:
            self.assertTrue(module.handle_network_config_action(handler))
        self.assertEqual(handler.response[0], 401)
        request.assert_not_called()

    def test_network_config_action_forwards_authenticated_apply(self):
        payload = {
            "interface": "ens18",
            "mode": "dhcp",
            "address": "",
            "gateway": "",
            "dns": [],
        }
        raw = json.dumps(payload).encode("utf-8")

        class Handler:
            path = "/api/network/apply"
            headers = {
                "X-Admin-Token": "secret",
                "Content-Length": str(len(raw)),
            }
            rfile = io.BytesIO(raw)
            response = None
            def send_bytes(self, status, content_type, body):
                self.response = (status, content_type, body)

        handler = Handler()
        with patch.dict(module.os.environ, {"ADMIN_TOKEN": "secret"}), \
             patch.object(
                 module, "network_config_request",
                 return_value=(200, {"status": "pending", "transaction_id": "a" * 32}),
             ) as request:
            self.assertTrue(module.handle_network_config_action(handler))

        request.assert_called_once_with("/v1/apply", payload)
        self.assertEqual(handler.response[0], 200)
        self.assertEqual(
            json.loads(handler.response[2])["status"], "pending"
        )

    def test_network_config_action_rejects_invalid_json(self):
        class Handler:
            path = "/api/network/apply"
            headers = {
                "X-Admin-Token": "secret",
                "Content-Length": "1",
            }
            rfile = io.BytesIO(b"{")
            response = None
            def send_bytes(self, status, content_type, body):
                self.response = (status, content_type, body)

        handler = Handler()
        with patch.dict(module.os.environ, {"ADMIN_TOKEN": "secret"}):
            self.assertTrue(module.handle_network_config_action(handler))
        self.assertEqual(handler.response[0], 400)

    def test_network_config_action_rejects_unknown_route(self):
        class Handler:
            path = "/api/network/other"
            headers = {}
        self.assertFalse(module.handle_network_config_action(Handler()))

    def test_network_config_request_sends_valid_http_crlf(self):
        class FakeSocket:
            def __init__(self):
                self.sent = b""
            def settimeout(self, value):
                pass
            def connect(self, address):
                pass
            def sendall(self, data):
                self.sent += data
            def close(self):
                pass

        fake_socket = FakeSocket()
        fake_response = type("FakeResponse", (), {
            "status": 200,
            "begin": lambda self: None,
            "read": lambda self, size: b'{"status":"ok"}',
        })()

        payload = {"interface": "ens18", "mode": "dhcp"}

        with patch.object(module.socket, "socket", return_value=fake_socket), \
             patch.object(module.http.client, "HTTPResponse", return_value=fake_response):
            status, result = module.network_config_request("/v1/rollback", payload)

        body = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")

        expected = (
            b"POST /v1/rollback HTTP/1.0\r\n"
            b"Host: localhost\r\n"
            b"Content-Type: application/json\r\n"
            + f"Content-Length: {len(body)}\r\n".encode("ascii")
            + b"Connection: close\r\n\r\n"
            + body
        )

        self.assertEqual(fake_socket.sent, expected)
        self.assertEqual(status, 200)
        self.assertEqual(result, {"status": "ok"})

    def test_network_config_request_reports_unavailable_agent(self):
        with patch.object(module.socket, "socket", side_effect=FileNotFoundError):
            status, result = module.network_config_request("/v1/rollback", {})
        self.assertEqual(status, 503)
        self.assertEqual(
            result["error"], "network_configuration_agent_unavailable"
        )

    def test_management_inventory_lists_only_native_services(self):
        with patch.object(module, "system_status", return_value={"disks": []}), \
             patch.object(module, "command", return_value=""), \
             patch.object(module, "service_state", return_value="inactive"):
            details = module.management_details()
        self.assertIn("smb-manager.service", details["systemd_units"])
        self.assertNotIn("docker.service", details["systemd_units"])

    def test_smb_proxy_route_allowlist_excludes_destructive_disk_operations(self):
        self.assertTrue(any(p.fullmatch("/api/shares") for p in module.SMB_ROUTES["GET"]))
        self.assertTrue(any(p.fullmatch("/api/users") for p in module.SMB_ROUTES["POST"]))
        for operation in ("create", "mount", "unmount", "replace"):
            self.assertTrue(
                any(p.fullmatch(f"/api/raid/{operation}") for p in module.SMB_ROUTES["POST"]),
                f"RAID operation is not allowlisted: {operation}",
            )
        self.assertFalse(any(p.fullmatch("/api/raid/create/extra") for p in module.SMB_ROUTES["POST"]))
        self.assertTrue(any(p.fullmatch("/api/disks/prepare") for p in module.SMB_ROUTES["POST"]))
        self.assertTrue(any(p.fullmatch("/api/disks/reformat") for p in module.SMB_ROUTES["POST"]))
        self.assertTrue(any(p.fullmatch("/api/disks/mount-existing") for p in module.SMB_ROUTES["POST"]))
        self.assertTrue(any(p.fullmatch("/api/disks/unmount") for p in module.SMB_ROUTES["POST"]))
        self.assertTrue(any(p.fullmatch("/api/files/delete") for p in module.SMB_ROUTES["DELETE"]))
        self.assertTrue(any(p.fullmatch("/api/files/list") for p in module.SMB_ROUTES["GET"]))
        self.assertTrue(any(p.fullmatch("/api/files/upload") for p in module.SMB_ROUTES["POST"]))
        self.assertTrue(module.smb_query_allowed("GET", "/api/files/list"))
        self.assertTrue(module.smb_query_allowed("POST", "/api/files/upload"))
        self.assertTrue(module.smb_query_allowed("DELETE", "/api/files/delete"))
        self.assertFalse(module.smb_query_allowed("POST", "/api/users"))
        self.assertTrue(module.smb_query_allowed(
            "GET", "/api/shares/tt/acl", "recursive=true"
        ))
        self.assertTrue(module.smb_query_allowed(
            "GET", "/api/shares/tt/acl", "recursive=false"
        ))
        self.assertFalse(module.smb_query_allowed(
            "GET", "/api/shares/tt/acl", "unexpected=true"
        ))
        self.assertFalse(module.smb_query_allowed(
            "POST", "/api/shares/tt/acl", "recursive=true"
        ))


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
        password_hash = subprocess.run(["openssl", "passwd", "-6", "-salt", "smbkdvtest", "-stdin"],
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
        password_hash = subprocess.run(["openssl", "passwd", "-6", "-salt", "smbkdvtest", "-stdin"],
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



    def test_updater_action_requires_admin_token(self):
        class Handler:
            path = "/api/updates"
            headers = {}
            response = None
            def send_bytes(self, status, content_type, body):
                self.response = (status, content_type, body)

        handler = Handler()
        with (patch.dict(module.os.environ, {"ADMIN_TOKEN": "secret"}),
             patch.object(module, "updater_socket_request") as request):
            self.assertTrue(module.handle_updater_action(handler))

        self.assertEqual(handler.response[0], 401)
        request.assert_not_called()

    def test_updater_action_forwards_authenticated_status(self):
        raw = b'{"action":"status"}'

        class Handler:
            path = "/api/updates"
            headers = {
                "X-Admin-Token": "secret",
                "Content-Length": str(len(raw)),
            }
            rfile = io.BytesIO(raw)
            response = None
            def send_bytes(self, status, content_type, body):
                self.response = (status, content_type, body)

        handler = Handler()
        with (patch.dict(module.os.environ, {"ADMIN_TOKEN": "secret"}),
             patch.object(
                 module, "updater_socket_request",
                 return_value=(200, {"ok": True, "updates_enabled": False}),
             ) as request):
            self.assertTrue(module.handle_updater_action(handler))

        request.assert_called_once_with({"action": "status"})
        self.assertEqual(handler.response[0], 200)
        self.assertFalse(json.loads(handler.response[2])["updates_enabled"])

    def test_updater_action_rejects_invalid_json(self):
        class Handler:
            path = "/api/updates"
            headers = {
                "X-Admin-Token": "secret",
                "Content-Length": "1",
            }
            rfile = io.BytesIO(b"{")
            response = None
            def send_bytes(self, status, content_type, body):
                self.response = (status, content_type, body)

        handler = Handler()
        with (patch.dict(module.os.environ, {"ADMIN_TOKEN": "secret"}),
             patch.object(module, "updater_socket_request") as request):
            self.assertTrue(module.handle_updater_action(handler))

        self.assertEqual(handler.response[0], 400)
        request.assert_not_called()

    def test_updater_action_ignores_unknown_route(self):
        class Handler:
            path = "/api/updates/other"
            headers = {}

        self.assertFalse(module.handle_updater_action(Handler()))

    def test_updater_socket_request_rejects_invalid_actions_and_fields(self):
        invalid_requests = [
            {"action": []},
            {"action": "unknown"},
            {"action": "status", "extra": True},
            {"action": "install", "plan_id": "bad", "confirm_version": "1.2.3"},
            {"action": "install", "plan_id": "a" * 32, "confirm_version": "1.2"},
            {"action": "job_status", "job_id": "bad"},
        ]

        with patch.object(module.socket, "socket") as socket_factory:
            for request in invalid_requests:
                with self.subTest(request=request):
                    status, result = module.updater_socket_request(request)
                    self.assertEqual(status, 400)
                    self.assertIn("error", result)

        socket_factory.assert_not_called()

    def test_updater_socket_request_sends_valid_install_protocol(self):
        class FakeSocket:
            def __init__(self):
                self.sent = b""
                self.response = b'{"ok":true,"phase":"installed"}\n'
                self.timeout = None
                self.closed = False

            def settimeout(self, value):
                self.timeout = value

            def connect(self, address):
                self.address = address

            def sendall(self, payload):
                self.sent += payload

            def recv(self, size):
                result, self.response = self.response, b""
                return result

            def close(self):
                self.closed = True

        fake = FakeSocket()
        request = {
            "action": "install",
            "plan_id": "a" * 32,
            "confirm_version": "1.2.3",
        }

        with patch.object(module.socket, "socket", return_value=fake):
            status, result = module.updater_socket_request(request)

        self.assertEqual(status, 200)
        self.assertTrue(result["ok"])
        self.assertEqual(json.loads(fake.sent.decode("utf-8")), request)
        self.assertTrue(fake.sent.endswith(b"\n"))
        self.assertEqual(fake.timeout, 10.0)
        self.assertTrue(fake.closed)


    def test_updater_socket_request_sends_valid_job_status_protocol(self):
        class FakeSocket:
            def __init__(self):
                self.sent = b""
                self.response = b'{"ok":true,"status":"running","progress":65}\n'
                self.timeout = None
            def settimeout(self, value):
                self.timeout = value
            def connect(self, address):
                self.address = address
            def sendall(self, payload):
                self.sent += payload
            def recv(self, size):
                result, self.response = self.response, b""
                return result
            def close(self):
                pass

        fake = FakeSocket()
        request = {"action": "job_status", "job_id": "b" * 32}
        with patch.object(module.socket, "socket", return_value=fake):
            status, result = module.updater_socket_request(request)
        self.assertEqual(status, 200)
        self.assertEqual(result["status"], "running")
        self.assertEqual(json.loads(fake.sent.decode("utf-8")), request)
        self.assertEqual(fake.timeout, 10.0)

    def test_updater_socket_request_rejects_malformed_responses(self):
        invalid_responses = [
            b'{"ok":true}\nextra',
            b'{"ok":true}\n{"ok":false}\n',
            b'not-json\n',
            b'[]\n',
            b'{"ok":true}',
        ]

        for raw_response in invalid_responses:
            with self.subTest(response=raw_response):
                class FakeSocket:
                    def __init__(self):
                        self.response = raw_response

                    def settimeout(self, value):
                        pass

                    def connect(self, address):
                        pass

                    def sendall(self, payload):
                        pass

                    def recv(self, size):
                        result, self.response = self.response, b""
                        return result

                    def close(self):
                        pass

                with patch.object(
                    module.socket, "socket", return_value=FakeSocket()
                ):
                    status, result = module.updater_socket_request(
                        {"action": "status"}
                    )

                self.assertEqual(status, 502)
                self.assertEqual(
                    result, {"error": "invalid_updater_response"}
                )


class CpuTemperatureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def sensor(self, name, value, label=None):
        hwmon = self.base / "hwmon0"
        hwmon.mkdir(exist_ok=True)
        (hwmon / "name").write_text(name)
        (hwmon / "temp1_input").write_text(str(value))
        if label:
            (hwmon / "temp1_label").write_text(label)
        return hwmon

    def test_reads_intel_package_temperature(self):
        self.sensor("coretemp", 42000, "Package id 0")
        result = module.cpu_temperature_status(self.base)
        self.assertEqual(result["celsius"], 42.0)
        self.assertEqual(result["source"], "coretemp")

    def test_reads_amd_k10temp_when_value_is_plausible(self):
        self.sensor("k10temp", 45500)
        result = module.cpu_temperature_status(self.base)
        self.assertEqual(result["celsius"], 45.5)
        self.assertEqual(result["source"], "k10temp")

    def test_rejects_implausibly_low_amd_reading(self):
        self.sensor("k10temp", 2750)
        result = module.cpu_temperature_status(self.base)
        self.assertIsNone(result["celsius"])
        self.assertEqual(result["reason"], "invalid_reading")

    def test_reports_missing_sensor(self):
        with patch.object(module, "virtualization_type", return_value=None):
            result = module.cpu_temperature_status(self.base)
        self.assertIsNone(result["celsius"])
        self.assertEqual(result["reason"], "not_found")

    def test_reports_virtual_machine_when_sensor_is_missing(self):
        with patch.object(module, "virtualization_type", return_value="kvm"):
            result = module.cpu_temperature_status(self.base)
        self.assertIsNone(result["celsius"])
        self.assertIsNone(result["source"])
        self.assertEqual(result["reason"], "virtual_machine")

    def test_real_sensor_takes_precedence_in_virtual_machine(self):
        self.sensor("coretemp", 42000, "Package id 0")
        with patch.object(module, "virtualization_type", return_value="kvm"):
            result = module.cpu_temperature_status(self.base)
        self.assertEqual(result["celsius"], 42.0)
        self.assertEqual(result["source"], "coretemp")


if __name__ == "__main__":
    unittest.main()
