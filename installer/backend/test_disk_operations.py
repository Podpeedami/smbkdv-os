import json
import subprocess
import unittest
from types import SimpleNamespace

from disk_guard import DiskIdentity, DiskSafetyError
from disk_operations import (
    InstallOperationError,
    partition_and_format,
    partition_path,
)


class DiskOperationsTests(unittest.TestCase):
    def setUp(self):
        self.identity = DiskIdentity(
            path="/dev/sdb",
            size_bytes=20_000_000_000,
            model="QEMU HARDDISK",
            serial="SAFE-SERIAL-001",
            wwn="",
            major_minor="8:16",
        )

    def fake_run(self, calls):
        def run(argv, **kwargs):
            calls.append((argv, kwargs))
            if argv[0] == "lsblk":
                payload = {"blockdevices": [{
                    "path": "/dev/sdb",
                    "type": "disk",
                    "children": [
                        {"path": "/dev/sdb1", "type": "part"},
                        {"path": "/dev/sdb2", "type": "part"},
                    ],
                }]}
                return SimpleNamespace(stdout=json.dumps(payload), stderr="")
            return SimpleNamespace(stdout="", stderr="")
        return run

    def test_requires_exact_second_confirmation_before_commands(self):
        calls = []
        with self.assertRaisesRegex(InstallOperationError, "repeat"):
            partition_and_format(
                self.identity,
                boot_mode="uefi",
                confirmed=True,
                confirmation_text="/dev/sda",
                revalidate=lambda: self.identity,
                run=self.fake_run(calls),
                exists=lambda _path: True,
            )
        self.assertEqual(calls, [])

    def test_uefi_partitions_and_formats_only_selected_disk(self):
        calls = []
        checks = []
        result = partition_and_format(
            self.identity,
            boot_mode="uefi",
            confirmed=True,
            confirmation_text="/dev/sdb",
            revalidate=lambda: checks.append(True) or self.identity,
            run=self.fake_run(calls),
            exists=lambda _path: True,
        )
        self.assertEqual(result, ("/dev/sdb1", "/dev/sdb2"))
        self.assertGreaterEqual(len(checks), 3)
        destructive = [args[0] for args in calls if args[0][0] in ("sfdisk", "mkfs.vfat", "mkfs.ext4")]
        self.assertEqual([x[0] for x in destructive], ["sfdisk", "mkfs.vfat", "mkfs.ext4"])
        self.assertTrue(all("/dev/sdb" in x or "/dev/sdb1" in x or "/dev/sdb2" in x for x in destructive))
        self.assertNotIn("/dev/sda", str(calls))
        inventory_call = next(args[0] for args in calls if args[0][0] == "lsblk")
        self.assertIn("--tree", inventory_call)

    def test_bios_does_not_format_bios_boot_partition(self):
        calls = []
        result = partition_and_format(
            self.identity,
            boot_mode="bios",
            confirmed=True,
            confirmation_text="/dev/sdb",
            revalidate=lambda: self.identity,
            run=self.fake_run(calls),
            exists=lambda _path: True,
        )
        self.assertEqual(result, ("/dev/sdb2",))
        commands = [entry[0][0] for entry in calls]
        self.assertNotIn("mkfs.vfat", commands)

    def test_identity_change_stops_before_formatting(self):
        calls = []
        checks = 0

        def revalidate():
            nonlocal checks
            checks += 1
            if checks == 2:
                raise DiskSafetyError("disk changed")
            return self.identity

        with self.assertRaisesRegex(DiskSafetyError, "changed"):
            partition_and_format(
                self.identity,
                boot_mode="uefi",
                confirmed=True,
                confirmation_text="/dev/sdb",
                revalidate=revalidate,
                run=self.fake_run(calls),
                exists=lambda _path: True,
            )
        commands = [entry[0][0] for entry in calls]
        self.assertEqual(commands, ["sfdisk"])


    def test_rejects_too_small_system_disk_before_commands(self):
        calls = []
        small = DiskIdentity(
            path="/dev/sdb", size_bytes=8 * 1024**3,
            model=self.identity.model, serial=self.identity.serial,
            wwn="", major_minor=self.identity.major_minor,
        )
        with self.assertRaisesRegex(InstallOperationError, "at least 16 GiB"):
            partition_and_format(
                small, boot_mode="uefi", confirmed=True,
                confirmation_text="/dev/sdb", revalidate=lambda: small,
                run=self.fake_run(calls), exists=lambda _path: True,
            )
        self.assertEqual(calls, [])

    def test_partition_nodes_must_appear(self):
        calls = []
        with self.assertRaisesRegex(InstallOperationError, "did not appear"):
            partition_and_format(
                self.identity,
                boot_mode="uefi",
                confirmed=True,
                confirmation_text="/dev/sdb",
                revalidate=lambda: self.identity,
                run=self.fake_run(calls),
                exists=lambda _path: False,
            )
        self.assertNotIn("mkfs.vfat", [entry[0][0] for entry in calls])

    def test_partition_path_handles_nvme_and_mmc(self):
        self.assertEqual(partition_path("/dev/nvme0n1", 2), "/dev/nvme0n1p2")
        self.assertEqual(partition_path("/dev/mmcblk0", 1), "/dev/mmcblk0p1")
        self.assertEqual(partition_path("/dev/sdb", 2), "/dev/sdb2")

    def test_rejects_unsupported_target(self):
        bad = DiskIdentity(
            path="/dev/sdb1",
            size_bytes=self.identity.size_bytes,
            model=self.identity.model,
            serial=self.identity.serial,
            wwn="",
            major_minor=self.identity.major_minor,
        )
        with self.assertRaisesRegex(InstallOperationError, "whole disk"):
            partition_and_format(
                bad,
                boot_mode="uefi",
                confirmed=True,
                confirmation_text="/dev/sdb1",
                revalidate=lambda: bad,
                run=self.fake_run([]),
                exists=lambda _path: True,
            )


if __name__ == "__main__":
    unittest.main()
