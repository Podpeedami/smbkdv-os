import json
import unittest

from disk_guard import DiskIdentity, DiskSafetyError, validate_target


class DiskGuardTests(unittest.TestCase):
    def setUp(self):
        self.node = {
            "name": "sdb",
            "path": "/dev/sdb",
            "type": "disk",
            "size": 20_000_000_000,
            "model": "QEMU HARDDISK",
            "serial": "SAFE-SERIAL-001",
            "wwn": "",
            "maj:min": "8:16",
            "rm": False,
            "ro": False,
            "fstype": None,
            "mountpoints": [None],
            "children": [],
        }
        self.expected = DiskIdentity.from_node(self.node)

    def run_inventory(self, node=None):
        payload = {"blockdevices": [node or self.node]}
        def fake_run(*args):
            return json.dumps(payload)
        return fake_run

    def validate(self, node=None, roots=None):
        return validate_target(
            self.expected,
            run=self.run_inventory(node),
            root_disks=roots if roots is not None else {"/dev/sda"},
            holders=lambda _path: [],
        )

    def test_accepts_unchanged_unmounted_disk_with_stable_identity(self):
        self.assertEqual(self.validate(), self.expected)

    def test_rejects_running_system_disk(self):
        with self.assertRaisesRegex(DiskSafetyError, "running system"):
            self.validate(roots={"/dev/sdb"})

    def test_rejects_capacity_change(self):
        changed = dict(self.node, size=21_000_000_000)
        with self.assertRaisesRegex(DiskSafetyError, "capacity changed"):
            self.validate(changed)

    def test_rejects_serial_change(self):
        changed = dict(self.node, serial="DIFFERENT")
        with self.assertRaisesRegex(DiskSafetyError, "serial/WWN changed"):
            self.validate(changed)

    def test_rejects_missing_stable_identity(self):
        changed = dict(self.node, serial="", wwn="")
        expected = DiskIdentity.from_node(changed)
        with self.assertRaisesRegex(DiskSafetyError, "no stable serial or WWN"):
            validate_target(
                expected,
                run=self.run_inventory(changed),
                root_disks={"/dev/sda"},
                holders=lambda _path: [],
            )

    def test_rejects_mounted_child_partition(self):
        child = {
            "name": "sdb1",
            "path": "/dev/sdb1",
            "type": "part",
            "fstype": "ext4",
            "mountpoints": ["/mnt/data"],
            "children": [],
        }
        changed = dict(self.node, children=[child])
        with self.assertRaisesRegex(DiskSafetyError, "is mounted"):
            self.validate(changed)

    def test_rejects_active_holders(self):
        with self.assertRaisesRegex(DiskSafetyError, "active device holders"):
            validate_target(
                self.expected,
                run=self.run_inventory(),
                root_disks={"/dev/sda"},
                holders=lambda _path: ["dm-0"],
            )


if __name__ == "__main__":
    unittest.main()
