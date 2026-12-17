import importlib.util
import json
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

SPEC = importlib.util.spec_from_file_location(
    "network_agent", Path(__file__).with_name("agent.py")
)
agent = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(agent)


class NetworkAgentTests(unittest.TestCase):
    def test_parses_current_resolvectl_link_format(self):
        output = "Global:\nLink 2 (ens18): 192.168.1.7\n"
        self.assertEqual(
            agent.parse_dns_by_interface(output),
            {"ens18": ["192.168.1.7"]},
        )

    def test_parses_multiple_links_and_legacy_format(self):
        output = (
            "Global: 9.9.9.9\n"
            "Link 2 (ens18): 192.168.1.7 192.168.1.8\n"
            "eth0: 8.8.8.8\n"
        )
        self.assertEqual(
            agent.parse_dns_by_interface(output),
            {
                "ens18": ["192.168.1.7", "192.168.1.8"],
                "eth0": ["8.8.8.8"],
            },
        )

    def test_global_dns_is_not_assigned_to_interface(self):
        self.assertEqual(
            agent.parse_dns_by_interface("Global: 1.1.1.1\n"),
            {},
        )

    def test_detects_physical_ethernet(self):
        class FakePath:
            def __init__(self, value):
                self.value = str(value)
                self.name = self.value.rsplit("/", 1)[-1]

            def __truediv__(self, part):
                return FakePath(self.value + "/" + part)

            def exists(self):
                return self.value.endswith("/device") or self.value.endswith("/type")

            def read_text(self, encoding=None):
                return "1"

        with patch.object(agent, "Path", FakePath):
            self.assertTrue(agent.is_physical_ethernet("ens18"))

    def test_rejects_wireless_interface(self):
        class FakePath:
            def __init__(self, value):
                self.value = str(value)

            def __truediv__(self, part):
                return FakePath(self.value + "/" + part)

            def exists(self):
                return self.value.endswith("/device") or self.value.endswith("/wireless")

            def read_text(self, encoding=None):
                return "1"

        with patch.object(agent, "Path", FakePath):
            self.assertFalse(agent.is_physical_ethernet("wlan0"))

    def test_rejects_virtual_interface_without_device(self):
        class FakePath:
            def __init__(self, value):
                self.value = str(value)

            def __truediv__(self, part):
                return FakePath(self.value + "/" + part)

            def exists(self):
                return False

        with patch.object(agent, "Path", FakePath):
            self.assertFalse(agent.is_physical_ethernet("docker0"))

    def test_rejects_unsafe_interface_name(self):
        self.assertFalse(agent.is_physical_ethernet("../ens18"))
        self.assertFalse(agent.is_physical_ethernet(""))

    def test_inventory_collects_interfaces_routes_and_dns(self):
        def fake_command(argv, timeout=5):
            if argv[1:4] == ["-j", "address", "show"]:
                return json.dumps([{
                    "ifname": "ens18",
                    "operstate": "UP",
                    "address": "00:11:22:33:44:55",
                    "addr_info": [{
                        "local": "192.168.1.177",
                        "prefixlen": 24,
                        "family": "inet",
                    }],
                }])
            if argv[1:5] == ["-j", "-4", "route", "show"]:
                return json.dumps([{"dev": "ens18", "gateway": "192.168.1.1"}])
            if argv[1:5] == ["-j", "-6", "route", "show"]:
                return "[]"
            if argv[0] == agent.RESOLVECTL:
                return "Global: 1.1.1.1\nens18: 1.1.1.1 8.8.8.8\n"
            if argv[0] == agent.SYSTEMCTL:
                return "active\n"
            return ""

        with patch.object(agent, "command", side_effect=fake_command):
            result = agent.inventory()

        self.assertEqual(result["networkd"], "active")
        self.assertEqual(result["interfaces"][0]["name"], "ens18")
        self.assertEqual(result["interfaces"][0]["gateways"], ["192.168.1.1"])
        self.assertEqual(result["interfaces"][0]["dns"], ["1.1.1.1", "8.8.8.8"])
        self.assertEqual(
            result["interfaces"][0]["addresses"][0]["address"],
            "192.168.1.177",
        )

    def test_invalid_json_returns_empty_inventory_sections(self):
        with patch.object(agent, "command", return_value="not-json"), \
             patch.object(agent, "command_stdout", return_value=""):
            result = agent.inventory()
        self.assertEqual(result["interfaces"], [])
        self.assertEqual(result["networkd"], "unknown")

    def test_networkd_inactive_status_is_preserved(self):
        def fake_run(argv, **kwargs):
            return SimpleNamespace(returncode=3, stdout="inactive\n", stderr="")
        with patch.object(agent.subprocess, "run", side_effect=fake_run):
            self.assertEqual(
                agent.command_stdout([agent.SYSTEMCTL, "is-active", "systemd-networkd.service"]),
                "inactive",
            )

    def test_networkd_failed_status_is_preserved(self):
        def fake_run(argv, **kwargs):
            return SimpleNamespace(returncode=3, stdout="failed\n", stderr="")
        with patch.object(agent.subprocess, "run", side_effect=fake_run):
            self.assertEqual(
                agent.command_stdout([agent.SYSTEMCTL, "is-active", "systemd-networkd.service"]),
                "failed",
            )

    def test_command_failure_is_safe(self):
        with patch.object(agent.subprocess, "run", side_effect=FileNotFoundError):
            self.assertEqual(agent.command(["/missing"]), "")

    def test_mutating_http_methods_are_read_only(self):
        class FakeHandler:
            response = None

            def send_json(self, status, payload):
                self.response = (status, payload)

        for method in ("do_POST", "do_PUT", "do_DELETE"):
            handler = FakeHandler()
            getattr(agent.Handler, method)(handler)
            self.assertEqual(handler.response[0], 405)
            self.assertEqual(handler.response[1]["error"], "read_only")

    def test_unknown_get_path_is_not_found(self):
        class FakeHandler:
            path = "/v1/other"
            response = None

            def send_json(self, status, payload):
                self.response = (status, payload)

        handler = FakeHandler()
        agent.Handler.do_GET(handler)
        self.assertEqual(handler.response[0], 404)


if __name__ == "__main__":
    unittest.main()
