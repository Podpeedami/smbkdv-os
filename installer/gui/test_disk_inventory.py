import unittest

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
