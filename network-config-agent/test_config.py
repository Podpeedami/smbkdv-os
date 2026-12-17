import importlib.util
import unittest
from pathlib import Path

SPEC = importlib.util.spec_from_file_location(
    "network_config", Path(__file__).with_name("config.py")
)
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)


class NetworkConfigTests(unittest.TestCase):
    def test_dhcp_configuration(self):
        result = module.render_network_file({
            "interface": "ens18",
            "mode": "dhcp",
        })
        self.assertEqual(
            result,
            "[Match]\nName=ens18\n\n[Network]\nDHCP=yes\n",
        )

    def test_static_configuration(self):
        result = module.render_network_file({
            "interface": "ens18",
            "mode": "static",
            "address": "192.168.1.177/24",
            "gateway": "192.168.1.1",
            "dns": ["1.1.1.1", "8.8.8.8"],
        })
        self.assertIn("Address=192.168.1.177/24\n", result)
        self.assertIn("Gateway=192.168.1.1\n", result)
        self.assertIn("DNS=1.1.1.1\n", result)
        self.assertIn("DNS=8.8.8.8\n", result)

    def test_rejects_invalid_interface(self):
        for interface in ("", "../eth0", "eth0;reboot", "interface-name-too-long"):
            with self.subTest(interface=interface):
                with self.assertRaises(ValueError):
                    module.validate_config({
                        "interface": interface,
                        "mode": "dhcp",
                    })

    def test_rejects_unknown_configuration_fields(self):
        with self.assertRaisesRegex(ValueError, "Unknown"):
            module.validate_config({
                "interface": "ens18",
                "mode": "dhcp",
                "unexpected": "value",
            })

    def test_rejects_unknown_mode(self):
        with self.assertRaises(ValueError):
            module.validate_config({"interface": "ens18", "mode": "auto"})

    def test_rejects_gateway_outside_subnet(self):
        with self.assertRaises(ValueError):
            module.validate_config({
                "interface": "ens18",
                "mode": "static",
                "address": "192.168.1.177/24",
                "gateway": "192.168.2.1",
                "dns": ["1.1.1.1"],
            })

    def test_rejects_invalid_dns(self):
        with self.assertRaises(ValueError):
            module.validate_config({
                "interface": "ens18",
                "mode": "static",
                "address": "192.168.1.177/24",
                "gateway": "192.168.1.1",
                "dns": ["not-an-ip"],
            })

    def test_rejects_empty_dns(self):
        with self.assertRaises(ValueError):
            module.validate_config({
                "interface": "ens18",
                "mode": "static",
                "address": "192.168.1.177/24",
                "gateway": "192.168.1.1",
                "dns": [],
            })


if __name__ == "__main__":
    unittest.main()
