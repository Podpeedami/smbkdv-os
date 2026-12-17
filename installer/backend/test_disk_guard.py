import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from disk_guard import DiskIdentity, DiskSafetyError, _root_disk_paths, validate_target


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

    def validate(self, node=None, roots=None, allowed_mountpoints=None):
        return validate_target(
            self.expected,
            run=self.run_inventory(node),
            root_disks=roots if roots is not None else {"/dev/sda"},
            holders=lambda _path: [],
            allowed_mountpoints=allowed_mountpoints,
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


    def test_allows_only_explicit_installer_mountpoints(self):
        child = {
            "name": "sdb2", "path": "/dev/sdb2", "type": "part",
            "fstype": "ext4", "mountpoints": ["/mnt/smbkdv-target"],
            "children": [],
        }
        mounted = dict(self.node, children=[child])
        self.assertEqual(
            self.validate(mounted, allowed_mountpoints={"/mnt/smbkdv-target"}),
            self.expected,
        )
        with self.assertRaisesRegex(DiskSafetyError, "is mounted"):
            self.validate(mounted, allowed_mountpoints={"/mnt/other"})

    def test_rejects_active_holders(self):
        with self.assertRaisesRegex(DiskSafetyError, "active device holders"):
            validate_target(
                self.expected,
                run=self.run_inventory(),
                root_disks={"/dev/sda"},
                holders=lambda _path: ["dm-0"],
            )


    def test_live_overlay_root_protects_physical_installer_medium(self):
        def fake_run(*args):
            if args[:2] == ("findmnt", "--noheadings"):
                mountpoint = args[-1]
                if mountpoint == "/":
                    return "overlay"
                if mountpoint == "/run/live/medium":
                    return "/dev/sr0"
                raise subprocess.CalledProcessError(1, args)
            if args[0] == "lsblk":
                return json.dumps({"blockdevices": [{
                    "path": "/dev/sr0", "type": "rom", "children": []
                }]})
            raise AssertionError(args)

        self.assertEqual(_root_disk_paths(fake_run), {"/dev/sr0"})

    def test_fails_closed_when_live_medium_cannot_be_identified(self):
        def fake_run(*args):
            if args[:2] == ("findmnt", "--noheadings"):
                if args[-1] == "/":
                    return "overlay"
                raise subprocess.CalledProcessError(1, args)
            raise AssertionError(args)

        with self.assertRaisesRegex(DiskSafetyError, "cannot identify"):
            _root_disk_paths(fake_run)


    def test_ventoy_mapper_resolves_when_dev_mapper_node_is_missing(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "class" / "block"
            devices = Path(temp) / "devices" / "pci" / "block" / "sdb"
            dm = root / "dm-0"
            (dm / "dm").mkdir(parents=True)
            (dm / "dm" / "name").write_text("ventoy\n")
            (dm / "slaves" / "sdb1").parent.mkdir(parents=True)
            (dm / "slaves" / "sdb1").touch()

            (devices / "sdb1").mkdir(parents=True)
            (devices / "sdb1" / "partition").write_text("1")
            (root / "sdb1").symlink_to(
                devices / "sdb1", target_is_directory=True
            )
            (root / "sdb").symlink_to(
                devices, target_is_directory=True
            )

            def fake_run(*args):
                if args[:2] == ("findmnt", "--noheadings"):
                    if args[-1] == "/":
                        return "overlay"
                    if args[-1] == "/run/live/medium":
                        return "/dev/mapper/ventoy"
                    raise subprocess.CalledProcessError(1, args)
                if args[0] == "lsblk" and "--inverse" in args:
                    raise subprocess.CalledProcessError(
                        32, args, stderr="lsblk inverse failed"
                    )
                raise AssertionError(args)

            self.assertEqual(
                _root_disk_paths(fake_run, sysfs_root=str(root)),
                {"/dev/sdb"},
            )

    def test_ventoy_mapper_falls_back_to_sysfs_physical_disk(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "class" / "block"
            devices = Path(temp) / "devices" / "pci" / "block" / "sdc"
            dev = Path(temp) / "dev"
            (dev / "mapper").mkdir(parents=True)
            (dev / "dm-0").touch()
            (dev / "mapper" / "ventoy").symlink_to("../dm-0")
            (devices / "sdc1").mkdir(parents=True)
            (devices / "sdc1" / "partition").write_text("1")
            (root / "dm-0" / "slaves").mkdir(parents=True)
            (root / "dm-0" / "slaves" / "sdc1").touch()
            (root / "sdc1").symlink_to(devices / "sdc1", target_is_directory=True)
            (root / "sdc").symlink_to(devices, target_is_directory=True)

            def fake_run(*args):
                if args[:2] == ("findmnt", "--noheadings"):
                    if args[-1] == "/":
                        return "overlay"
                    if args[-1] == "/run/live/medium":
                        return str(dev / "mapper" / "ventoy")
                    raise subprocess.CalledProcessError(1, args)
                if args[0] == "lsblk" and "--inverse" in args:
                    raise subprocess.CalledProcessError(32, args, stderr="lsblk inverse failed")
                raise AssertionError(args)

            self.assertEqual(
                _root_disk_paths(fake_run, sysfs_root=str(root)),
                {"/dev/sdc"},
            )
            from disk_guard import _sysfs_backing_disks
            self.assertEqual(
                _sysfs_backing_disks(str(dev / "mapper" / "ventoy") + "[/live]", sysfs_root=str(root)),
                {"/dev/sdc"},
            )


if __name__ == "__main__":
    unittest.main()
