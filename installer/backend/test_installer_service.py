import json
import unittest

from disk_guard import DiskSafetyError
from installer_service import handle_request


class InstallerServiceTests(unittest.TestCase):
    def setUp(self):
        self.node = {
            "name": "sdb", "path": "/dev/sdb", "type": "disk",
            "size": 20_000_000_000, "model": "QEMU HARDDISK",
            "serial": "SAFE-SERIAL-001", "wwn": "", "maj:min": "8:16",
            "rm": False, "ro": False, "fstype": None,
            "mountpoints": [None], "children": [],
        }
        self.request = {
            "protocol": 1,
            "action": "preflight",
            "identity": {
                "path": "/dev/sdb",
                "size_bytes": 20_000_000_000,
                "model": "QEMU HARDDISK",
                "serial": "SAFE-SERIAL-001",
                "wwn": "",
                "major_minor": "8:16",
            },
        }

    def invoke(self, request=None, node=None):
        def fake_run(*args):
            return json.dumps({"blockdevices": [node or self.node]})
        return handle_request(
            request or self.request, run=fake_run, root_disks={"/dev/sda"},
            holders=lambda _path: [],
        )

    def test_accepts_strict_read_only_preflight(self):
        result = self.invoke()
        self.assertTrue(result["ok"])
        self.assertEqual(result["identity"]["path"], "/dev/sdb")
        self.assertIn("No disk changes", result["message"])

    def test_rejects_unknown_action(self):
        request = dict(self.request, action="format")
        with self.assertRaisesRegex(ValueError, "unsupported"):
            self.invoke(request)

    def test_rejects_extra_request_fields(self):
        request = dict(self.request, command="mkfs")
        with self.assertRaisesRegex(ValueError, "exactly"):
            self.invoke(request)

    def test_rejects_partition_path(self):
        request = dict(self.request)
        request["identity"] = dict(self.request["identity"], path="/dev/sdb1")
        with self.assertRaisesRegex(ValueError, "whole-disk"):
            self.invoke(request)

    def test_rejects_unstable_identity(self):
        request = dict(self.request)
        request["identity"] = dict(self.request["identity"], serial="", wwn="")
        with self.assertRaisesRegex(ValueError, "stable"):
            self.invoke(request)

    def test_rejects_changed_device(self):
        changed = dict(self.node, size=21_000_000_000)
        with self.assertRaisesRegex(DiskSafetyError, "capacity changed"):
            self.invoke(node=changed)


if __name__ == "__main__":
    unittest.main()
