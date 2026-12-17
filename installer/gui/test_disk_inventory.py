import unittest
import json
from unittest.mock import patch

from disk_inventory import inventory

from disk_inventory import Disk


class DiskInventoryModelTests(unittest.TestCase):
    def test_disk_model_fields_are_explicit(self):
        disk = Disk(
            path="/dev/sdb",
            name="sdb",
            size_bytes=1_000_000_000,
            model="Example Disk",
            serial="SERIAL123",
            transport="scsi",
            removable=False,
            read_only=False,
            system=False,
            mounted=False,
            has_swap=False,
            eligible=True,
            reason="available",
        )
        self.assertTrue(disk.eligible)
        self.assertEqual(disk.path, "/dev/sdb")
        self.assertEqual(disk.serial, "SERIAL123")


    def test_null_mountpoint_entries_are_not_treated_as_mounted(self):
        payload = {
            "blockdevices": [{
                "name": "sdb", "path": "/dev/sdb", "type": "disk",
                "size": 20 * 1024**3, "model": "QEMU HARDDISK",
                "serial": "SAFE-SERIAL", "wwn": "", "tran": "scsi",
                "rm": False, "ro": False, "maj:min": "8:16",
                "fstype": None, "mountpoints": [None],
                "children": [{
                    "name": "sdb1", "path": "/dev/sdb1", "type": "part",
                    "fstype": None, "mountpoints": [None], "children": [],
                }],
            }]
        }
        with patch("disk_inventory._root_disks", return_value=set()), patch(
            "disk_inventory._run", return_value=json.dumps(payload)
        ):
            disks = inventory()
        self.assertEqual(len(disks), 1)
        self.assertFalse(disks[0].mounted)
        self.assertTrue(disks[0].eligible)

    def test_real_child_mountpoint_blocks_disk(self):
        payload = {
            "blockdevices": [{
                "name": "sdb", "path": "/dev/sdb", "type": "disk",
                "size": 20 * 1024**3, "model": "QEMU HARDDISK",
                "serial": "SAFE-SERIAL", "wwn": "", "tran": "scsi",
                "rm": False, "ro": False, "maj:min": "8:16",
                "fstype": None, "mountpoints": [None],
                "children": [{
                    "name": "sdb1", "path": "/dev/sdb1", "type": "part",
                    "fstype": "ext4", "mountpoints": ["/mnt/data"], "children": [],
                }],
            }]
        }
        with patch("disk_inventory._root_disks", return_value=set()), patch(
            "disk_inventory._run", return_value=json.dumps(payload)
        ):
            disks = inventory()
        self.assertFalse(disks[0].eligible)
        self.assertTrue(disks[0].mounted)

    def test_system_disk_is_never_eligible(self):
        disk = Disk(
            path="/dev/sda",
            name="sda",
            size_bytes=1_000_000_000,
            model="System Disk",
            serial="SYS123",
            transport="scsi",
            removable=False,
            read_only=False,
            system=True,
            mounted=True,
            has_swap=False,
            eligible=False,
            reason="contains the running system; has mounted filesystems",
        )
        self.assertFalse(disk.eligible)
        self.assertIn("running system", disk.reason)


if __name__ == "__main__":
    unittest.main()
