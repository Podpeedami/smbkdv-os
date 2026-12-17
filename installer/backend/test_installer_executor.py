import json
import unittest
from types import SimpleNamespace

from disk_guard import DiskIdentity, DiskSafetyError
from installer_executor import InstallRequestError, execute_install_request


class InstallerExecutorTests(unittest.TestCase):
    def setUp(self):
        self.identity = DiskIdentity(
            path="/dev/sdb", size_bytes=20_000_000_000,
            model="QEMU HARDDISK", serial="SAFE-SERIAL-001",
            wwn="", major_minor="8:16",
        )
        self.request = {
            "protocol": 1,
            "action": "install",
            "identity": self.identity.to_dict(),
            "confirmation": "/dev/sdb",
            "config": {
                "hostname": "smbkdv",
                "username": "admin",
                "timezone": "Europe/Berlin",
                "password_hash": "$6$rounds=5000$salt$" + "a" * 86,
                "locale": "en_US.UTF-8",
                "keyboard": "us",
                "boot_mode": "uefi",
                "network_interface": "ens18",
                "network_mode": "dhcp",
                "network_address": "",
                "network_gateway": "",
                "network_dns": "",
            },
        }

    def run_install(self, *args, **kwargs):
        kwargs.setdefault("boot_mode_detector", lambda: "uefi")
        return execute_install_request(*args, **kwargs)

    def inventory(self, changed=False):
        selected = {
            "name": "sdb", "path": "/dev/sdb", "type": "disk",
            "size": 21_000_000_000 if changed else 20_000_000_000,
            "model": "QEMU HARDDISK", "serial": "SAFE-SERIAL-001",
            "wwn": "", "maj:min": "8:16", "rm": False, "ro": False,
            "fstype": None, "mountpoints": [None], "children": [],
        }
        def run(*args):
            if args[0] == "findmnt":
                if args[-1] == "/":
                    return "/dev/sda1\n"
                raise OSError("no live medium mount in test")
            if args[0] == "lsblk" and "--inverse" in args:
                return json.dumps({"blockdevices": [{"path": "/dev/sda", "type": "disk"}]})
            return json.dumps({"blockdevices": [selected]})
        return run

    def test_requires_exact_destructive_confirmation(self):
        request = dict(self.request, confirmation="/dev/sda")
        with self.assertRaisesRegex(InstallRequestError, "exactly match"):
            execute_install_request(request, inventory_run=self.inventory())

    def test_rejects_extra_fields_and_unexpected_actions(self):
        request = dict(self.request, shell="mkfs")
        with self.assertRaisesRegex(InstallRequestError, "exactly"):
            execute_install_request(request)
        request = dict(self.request, action="preflight")
        with self.assertRaisesRegex(InstallRequestError, "unsupported"):
            execute_install_request(request)

    def test_revalidates_before_partitioning_and_bootstrap(self):
        calls = []
        def partitioner(expected, **kwargs):
            calls.append("partition")
            self.assertEqual(kwargs["confirmation_text"], "/dev/sdb")
            self.assertEqual(kwargs["revalidate"](), self.identity)
        def bootstrapper(expected, config, **kwargs):
            calls.append("bootstrap")
            self.assertEqual(kwargs["revalidate"](), self.identity)
            self.assertEqual(config.boot_mode, "uefi")
        events = []
        result = execute_install_request(
            self.request, inventory_run=self.inventory(),
            partitioner=partitioner, bootstrapper=bootstrapper,
            progress=lambda stage, percent, message: events.append((stage, percent)),
        )
        self.assertTrue(result["ok"])
        self.assertEqual(calls, ["partition", "bootstrap"])
        self.assertEqual(events, [("preflight", 2), ("partitioning", 5), ("debian", 10), ("complete", 100)])

    def test_changed_identity_stops_before_bootstrap(self):
        calls = []
        def partitioner(expected, **kwargs):
            calls.append("partition")
            kwargs["revalidate"]()
        def bootstrapper(*args, **kwargs):
            calls.append("bootstrap")
        with self.assertRaisesRegex(DiskSafetyError, "capacity changed"):
            execute_install_request(
                self.request, inventory_run=self.inventory(changed=True),
                partitioner=partitioner, bootstrapper=bootstrapper,
            )
        self.assertEqual(calls, [])


    def test_identity_change_during_partitioning_stops_before_bootstrap(self):
        calls = []
        inventory_calls = 0
        def changing_inventory(*args):
            nonlocal inventory_calls
            if args[0] == "findmnt":
                if args[-1] == "/":
                    return "/dev/sda1\\n"
                raise OSError("no live medium mount in test")
            if args[0] == "lsblk" and "--inverse" in args:
                return json.dumps({"blockdevices": [{"path": "/dev/sda", "type": "disk"}]})
            if args[0] == "lsblk" and "--bytes" in args:
                inventory_calls += 1
                selected = {
                    "name": "sdb", "path": "/dev/sdb", "type": "disk",
                    "size": 20_000_000_000 if inventory_calls == 1 else 19_000_000_000,
                    "model": "QEMU HARDDISK", "serial": "SAFE-SERIAL-001",
                    "wwn": "", "maj:min": "8:16", "rm": False, "ro": False,
                    "fstype": None, "mountpoints": [None], "children": [],
                }
                return json.dumps({"blockdevices": [selected]})
            raise AssertionError(args)
        def partitioner(expected, **kwargs):
            calls.append("partition")
            kwargs["revalidate"]()
        def bootstrapper(*args, **kwargs):
            calls.append("bootstrap")
        with self.assertRaisesRegex(DiskSafetyError, "capacity changed"):
            execute_install_request(
                self.request, inventory_run=changing_inventory,
                partitioner=partitioner, bootstrapper=bootstrapper,
            )
        self.assertEqual(calls, ["partition"])
        self.assertEqual(inventory_calls, 2)


    def test_rejects_boot_mode_that_does_not_match_live_firmware(self):
        with self.assertRaisesRegex(InstallRequestError, "does not match the firmware"):
            execute_install_request(
                self.request,
                boot_mode_detector=lambda: "bios",
            )

    def test_bootstrap_failure_is_returned_to_caller(self):
        def partitioner(*args, **kwargs):
            pass
        def bootstrapper(*args, **kwargs):
            raise RuntimeError("simulated debootstrap failure")
        with self.assertRaisesRegex(RuntimeError, "simulated"):
            execute_install_request(
                self.request, inventory_run=self.inventory(),
                partitioner=partitioner, bootstrapper=bootstrapper,
            )


if __name__ == "__main__":
    unittest.main()
