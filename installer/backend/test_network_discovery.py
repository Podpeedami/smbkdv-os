import tempfile
import unittest
from pathlib import Path

from network_discovery import discover_network_interfaces


class NetworkDiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "devices").mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def add_interface(self, name, ethernet=True, physical=True, wireless=False):
        interface = self.root / name
        interface.mkdir()
        if physical:
            device = self.root / "devices" / name
            device.mkdir()
            (interface / "device").symlink_to(device, target_is_directory=True)
        (interface / "type").write_text(
            "1\n" if ethernet else "801\n",
            encoding="ascii",
        )
        if wireless:
            (interface / "wireless").mkdir()

    def test_detects_physical_ethernet(self):
        self.add_interface("ens18")
        self.assertEqual(discover_network_interfaces(self.root), ["ens18"])

    def test_excludes_wireless_interface(self):
        self.add_interface("wlan0", wireless=True)
        self.assertEqual(discover_network_interfaces(self.root), [])

    def test_excludes_virtual_interface_without_device(self):
        self.add_interface("docker0", physical=False)
        self.assertEqual(discover_network_interfaces(self.root), [])

    def test_excludes_non_ethernet_physical_device(self):
        self.add_interface("ib0", ethernet=False)
        self.assertEqual(discover_network_interfaces(self.root), [])

    def test_returns_sorted_interfaces(self):
        self.add_interface("ens19")
        self.add_interface("ens18")
        self.assertEqual(
            discover_network_interfaces(self.root),
            ["ens18", "ens19"],
        )

    def test_missing_root_returns_empty_list(self):
        self.assertEqual(
            discover_network_interfaces(self.root / "missing"),
            [],
        )


if __name__ == "__main__":
    unittest.main()
