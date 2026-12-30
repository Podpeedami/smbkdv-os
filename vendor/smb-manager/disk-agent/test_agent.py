#!/usr/bin/env python3
"""Regression tests for disk-agent inventory normalization."""
import unittest
from unittest.mock import patch

import agent



class AptSourceBootstrapTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.temp = tempfile.TemporaryDirectory()
        self.base = __import__("pathlib").Path(self.temp.name)
        self.os_release = self.base / "os-release"
        self.sources_list = self.base / "sources.list"
        self.sources_dir = self.base / "sources.list.d"
        self.sources_dir.mkdir()
        self.sources_file = self.sources_dir / "smbkdv-debian.sources"
        self.patches = [
            patch.object(agent, "OS_RELEASE", self.os_release),
            patch.object(agent, "APT_SOURCES_LIST", self.sources_list),
            patch.object(agent, "APT_SOURCES_DIR", self.sources_dir),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.temp.cleanup()

    def test_creates_official_trixie_sources_when_none_exist(self):
        self.os_release.write_text("ID=debian" + chr(10) + "VERSION_CODENAME=trixie" + chr(10))
        self.assertTrue(agent.ensure_debian_apt_sources())
        content = self.sources_file.read_text()
        self.assertIn("Suites: trixie trixie-updates", content)
        self.assertIn("Suites: trixie-security", content)
        self.assertIn("Components: main contrib non-free non-free-firmware", content)
        self.assertEqual(self.sources_file.stat().st_mode & 0o777, 0o644)

    def test_does_not_replace_existing_active_sources(self):
        self.sources_list.write_text("deb https://mirror.example/debian trixie main" + chr(10))
        self.assertFalse(agent.ensure_debian_apt_sources())
        self.assertFalse(self.sources_file.exists())

    def test_rejects_non_debian_target(self):
        self.os_release.write_text("ID=ubuntu" + chr(10) + "VERSION_CODENAME=noble" + chr(10))
        with self.assertRaises(RuntimeError):
            agent.ensure_debian_apt_sources()

class CleanDeviceTests(unittest.TestCase):
    def test_deduplicates_mountpoints_preserving_order(self):
        raw = {
            "name": "sdb1",
            "type": "part",
            "mountpoints": [
                "/mnt/smb-manager/data",
                "/mnt/smb-manager/data",
                "/media/backup",
                "/mnt/smb-manager/data",
            ],
        }

        cleaned = agent.clean_device(raw)

        self.assertEqual(
            cleaned["mountpoints"],
            ["/mnt/smb-manager/data", "/media/backup"],
        )

    def test_deduplicates_mountpoints_recursively(self):
        raw = {
            "name": "sdb",
            "type": "disk",
            "mountpoints": [],
            "children": [
                {
                    "name": "sdb1",
                    "type": "part",
                    "mountpoints": ["/data", "/data"],
                }
            ],
        }

        cleaned = agent.clean_device(raw)

        self.assertEqual(cleaned["mountpoints"], [])
        self.assertEqual(cleaned["children"][0]["mountpoints"], ["/data"])

    def test_keeps_null_mountpoints(self):
        raw = {"name": "sdb1", "type": "part", "mountpoints": [None]}

        cleaned = agent.clean_device(raw)

        self.assertEqual(cleaned["mountpoints"], [None])


class RaidKernelPreflightTests(unittest.TestCase):
    def test_skips_modprobe_when_raid1_personality_is_already_active(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            mdstat = Path(directory) / "mdstat"
            mdstat.write_text("Personalities : [raid1]" + chr(10))
            with patch.object(agent, "command") as run:
                agent.ensure_raid_kernel_support("raid1", "/usr/sbin/modprobe", mdstat)
        run.assert_not_called()

    def test_loads_and_verifies_raid1_personality_when_not_active(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            mdstat = Path(directory) / "mdstat"
            mdstat.write_text("Personalities :" + chr(10))

            def load_personality(args, timeout):
                self.assertEqual(args, ["/usr/sbin/modprobe", "raid1"])
                self.assertEqual(timeout, 15)
                mdstat.write_text("Personalities : [raid1]" + chr(10))

            with patch.object(agent.os.path, "isfile", return_value=True), patch.object(agent.os, "access", return_value=True), patch.object(agent, "command", side_effect=load_personality) as run:
                agent.ensure_raid_kernel_support("raid1", "/usr/sbin/modprobe", mdstat)
        run.assert_called_once()

    def test_rejects_missing_kernel_personality_before_disk_operations(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            mdstat = Path(directory) / "mdstat"
            mdstat.write_text("Personalities :" + chr(10))
            with patch.object(agent.os.path, "isfile", return_value=True), patch.object(agent.os, "access", return_value=True), patch.object(agent, "command") as run:
                with self.assertRaisesRegex(agent.AgentError, "disks were not modified"):
                    agent.ensure_raid_kernel_support("raid1", "/usr/sbin/modprobe", mdstat)
        run.assert_called_once_with(["/usr/sbin/modprobe", "raid1"], timeout=15)

    def test_reports_modprobe_failure_without_touching_disks(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as directory:
            mdstat = Path(directory) / "mdstat"
            mdstat.write_text("Personalities :" + chr(10))
            with patch.object(agent.os.path, "isfile", return_value=True), patch.object(agent.os, "access", return_value=True), patch.object(agent, "command", side_effect=agent.AgentError(500, "Operation not permitted")):
                with self.assertRaisesRegex(agent.AgentError, "Operation not permitted"):
                    agent.ensure_raid_kernel_support("raid1", "/usr/sbin/modprobe", mdstat)


class StaleMdDeviceNodeTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path

        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.dev = self.root / "dev"
        self.sys_dev_block = self.root / "sys" / "dev" / "block"
        self.dev.mkdir()
        self.sys_dev_block.mkdir(parents=True)

    def tearDown(self):
        self.temp.cleanup()

    def test_removes_orphaned_md_block_device_node(self):
        node = self.dev / "md127"
        node.touch()
        with patch.object(agent.stat, "S_ISBLK", return_value=True):
            with patch.object(agent.os, "major", return_value=9):
                with patch.object(agent.os, "minor", return_value=127):
                    removed = agent.cleanup_stale_md_device_nodes(self.dev, self.sys_dev_block)
        self.assertEqual(removed, [str(node)])
        self.assertFalse(node.exists())

    def test_keeps_md_node_that_has_a_live_sysfs_device(self):
        node = self.dev / "md127"
        node.touch()
        (self.sys_dev_block / "9:127").touch()
        with patch.object(agent.stat, "S_ISBLK", return_value=True):
            with patch.object(agent.os, "major", return_value=9):
                with patch.object(agent.os, "minor", return_value=127):
                    removed = agent.cleanup_stale_md_device_nodes(self.dev, self.sys_dev_block)
        self.assertEqual(removed, [])
        self.assertTrue(node.exists())

    def test_keeps_non_md_block_device_nodes(self):
        node = self.dev / "md127"
        node.touch()
        with patch.object(agent.stat, "S_ISBLK", return_value=True):
            with patch.object(agent.os, "major", return_value=8):
                with patch.object(agent.os, "minor", return_value=127):
                    removed = agent.cleanup_stale_md_device_nodes(self.dev, self.sys_dev_block)
        self.assertEqual(removed, [])
        self.assertTrue(node.exists())

    def test_refuses_cleanup_when_sysfs_is_unavailable(self):
        with self.assertRaisesRegex(agent.AgentError, "refusing cleanup"):
            agent.cleanup_stale_md_device_nodes(self.dev, self.root / "missing")


class RaidDeviceResolutionTests(unittest.TestCase):
    def test_resolves_missing_alias_using_mdadm_uuid(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sys_block = root / "sys" / "block"
            dev_root = root / "dev"
            uuid_file = sys_block / "md127" / "md" / "uuid"
            uuid_file.parent.mkdir(parents=True)
            dev_root.mkdir()
            uuid_file.write_text("5a6ee63d:0aca6923:cc8b0842:c1279e7f\n")
            device = dev_root / "md127"
            device.touch()

            scan = (
                "ARRAY /dev/md/smbkdv:data metadata=1.2 "
                "name=smbkdv:data UUID=5a6ee63d:0aca6923:cc8b0842:c1279e7f"
            )

            with patch.object(agent, "command", return_value=scan):
                with patch.object(agent.stat, "S_ISBLK", return_value=True):
                    result = agent.resolve_raid_device(
                        "data", sys_block=sys_block, dev_root=dev_root
                    )

            self.assertEqual(result, str(device))

    def test_resolves_hyphenated_sysfs_uuid_against_colon_mdadm_uuid(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sys_block = root / "sys" / "block"
            dev_root = root / "dev"
            uuid_file = sys_block / "md127" / "md" / "uuid"
            uuid_file.parent.mkdir(parents=True)
            dev_root.mkdir()
            uuid_file.write_text("5d3cb9fb-4270-010c-7d44-1bce4d3c8b62\n")
            device = dev_root / "md127"
            device.touch()

            scan = (
                "ARRAY /dev/md/data metadata=1.2 "
                "name=smbkdv:data UUID=5d3cb9fb:4270010c:7d441bce:4d3c8b62"
            )

            with patch.object(agent, "command", return_value=scan):
                with patch.object(agent.stat, "S_ISBLK", return_value=True):
                    result = agent.resolve_raid_device(
                        "data", sys_block=sys_block, dev_root=dev_root
                    )

            self.assertEqual(result, str(device))

    def test_rejects_missing_sysfs_uuid_match(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sys_block = root / "sys" / "block"
            dev_root = root / "dev"
            uuid_file = sys_block / "md127" / "md" / "uuid"
            uuid_file.parent.mkdir(parents=True)
            dev_root.mkdir()
            uuid_file.write_text("11111111:22222222:33333333:44444444\n")

            scan = (
                "ARRAY /dev/md/smbkdv:data metadata=1.2 "
                "name=smbkdv:data UUID=5a6ee63d:0aca6923:cc8b0842:c1279e7f"
            )

            with patch.object(agent, "command", return_value=scan):
                with self.assertRaisesRegex(agent.AgentError, "one block device"):
                    agent.resolve_raid_device(
                        "data", sys_block=sys_block, dev_root=dev_root
                    )

    def test_rejects_ambiguous_mdadm_name(self):
        scan = "\n".join([
            "ARRAY /dev/md127 metadata=1.2 name=host:data UUID=11111111:22222222:33333333:44444444",
            "ARRAY /dev/md128 metadata=1.2 name=other:data UUID=55555555:66666666:77777777:88888888",
        ])
        with patch.object(agent, "command", return_value=scan):
            with self.assertRaisesRegex(agent.AgentError, "by MD UUID"):
                agent.resolve_raid_device("data")




class MdadmArrayConfigTests(unittest.TestCase):
    def test_writes_real_newline_and_rejects_duplicate(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "mdadm.conf"
            scan = (
                "ARRAY /dev/md/smbkdv:data metadata=1.2 "
                "name=smbkdv:data UUID=5a6ee63d:0aca6923:cc8b0842:c1279e7f"
            )

            with patch.object(agent, "MDADM_CONF", config):
                with patch.object(agent, "command", return_value=scan):
                    agent._write_mdadm_array_config("/dev/md/data")

                    content = config.read_text(encoding="utf-8")
                    self.assertTrue(content.endswith("\n"))
                    self.assertNotIn("\\n", content)
                    self.assertEqual(len(content.splitlines()), 1)
                    self.assertIn("UUID=5a6ee63d:0aca6923:cc8b0842:c1279e7f", content)

                    with self.assertRaisesRegex(agent.AgentError, "already registered"):
                        agent._write_mdadm_array_config("/dev/md/data")

                    self.assertEqual(config.read_text(encoding="utf-8"), content)


class RaidValidationTests(unittest.TestCase):
    def test_mdadm_create_uses_posix_compatible_array_name(self):
        args = agent.build_mdadm_create_args(
            "raid1", "data", ["/dev/sdb", "/dev/sdc"]
        )
        self.assertIn("--name=data", args)
        self.assertNotIn("--name=smbkdv:data", args)
        self.assertIn("--bitmap=internal", args)

    def disk(self, path, serial):
        return {
            "device": path,
            "expected_serial": serial,
            "expected_size": 1000000000,
            "expected_maj_min": "8:16",
        }

    def test_accepts_two_unique_disks_for_raid1(self):
        validated = [
            {"path": "/dev/sdb", "serial": "disk-b"},
            {"path": "/dev/sdc", "serial": "disk-c"},
        ]
        with patch.object(agent, "validate_target", side_effect=validated):
            level, name, disks = agent.validate_raid_spec({
                "level": "raid1", "name": "mirror",
                "disks": [self.disk("/dev/sdb", "disk-b"), self.disk("/dev/sdc", "disk-c")],
            })
        self.assertEqual(level, "raid1")
        self.assertEqual(name, "mirror")
        self.assertEqual(disks, validated)

    def test_rejects_unsupported_level(self):
        with self.assertRaises(agent.AgentError):
            agent.validate_raid_spec({"level": "raid5", "name": "data", "disks": []})

    def test_rejects_too_few_disks(self):
        with self.assertRaises(agent.AgentError):
            agent.validate_raid_spec({
                "level": "raid0", "name": "data",
                "disks": [self.disk("/dev/sdb", "disk-b")],
            })

    def test_rejects_duplicate_device_paths(self):
        disk = self.disk("/dev/sdb", "disk-b")
        with self.assertRaises(agent.AgentError):
            agent.validate_raid_spec({
                "level": "raid1", "name": "mirror", "disks": [disk, dict(disk)],
            })

    def test_rejects_invalid_array_name(self):
        with self.assertRaises(agent.AgentError):
            agent.validate_raid_spec({
                "level": "raid1", "name": "../root",
                "disks": [self.disk("/dev/sdb", "disk-b"), self.disk("/dev/sdc", "disk-c")],
            })

    def test_rejects_duplicate_serial_numbers(self):
        validated = [
            {"path": "/dev/sdb", "serial": "same"},
            {"path": "/dev/sdc", "serial": "same"},
        ]
        with patch.object(agent, "validate_target", side_effect=validated):
            with self.assertRaises(agent.AgentError):
                agent.validate_raid_spec({
                    "level": "raid1", "name": "mirror",
                    "disks": [self.disk("/dev/sdb", "same"), self.disk("/dev/sdc", "same")],
                })



class RaidServiceSandboxTests(unittest.TestCase):
    def test_disk_agent_allows_mdadm_sysfs_array_creation_without_module_loading(self):
        from pathlib import Path

        unit = Path(__file__).with_name("smb-disk-agent.service").read_text(encoding="utf-8")
        self.assertIn("ProtectKernelTunables=no", unit)
        self.assertNotIn("ProtectKernelTunables=yes", unit)
        self.assertIn("ProtectKernelModules=yes", unit)
        self.assertIn("PrivateDevices=no", unit)
        self.assertRegex(unit, r"(?m)^RuntimeDirectory=.*(?:^|\s)mdadm(?:\s|$)")
        self.assertIn("CAP_SYS_ADMIN", unit)
        self.assertRegex(unit, r"(?m)^CapabilityBoundingSet=.*(?:^|\s)CAP_MKNOD(?:\s|$)")

    def test_disk_agent_allows_mdadm_runtime_state_writes(self):
        from pathlib import Path

        unit = Path(__file__).with_name("smb-disk-agent.service").read_text(encoding="utf-8")
        self.assertRegex(unit, r"(?m)^ReadWritePaths=.*(?:^|\s)/run/mdadm(?:\s|$)")




class RaidCreationOrderingTests(unittest.TestCase):
    def test_raid_creation_does_not_pre_wipe_members_before_mdadm(self):
        import inspect

        source = inspect.getsource(agent.create_raid_array)
        self.assertNotIn("WIPEFS", source)
        self.assertNotIn("SGDISK", source)
        self.assertIn("build_mdadm_create_args(level, name, paths)", source)
        self.assertIn("command([*mdadm_args, *paths], timeout=300)", source)


class RaidResolvedDeviceUseTests(unittest.TestCase):
    def test_create_uses_resolved_device_for_mkfs_blkid_and_result(self):
        import tempfile
        from contextlib import ExitStack
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mount_root = root / "mounts"
            mount_root.mkdir()
            fstab = root / "fstab"
            fstab.write_text("")
            mdadm_conf = root / "mdadm.conf"
            calls = []
            filesystem_uuid = "12345678-1234-1234-1234-123456789abc"

            def fake_command(args, timeout=30):
                calls.append(args)
                if args[0] == agent.BLKID:
                    return filesystem_uuid
                if args[0] == agent.SYSTEMD_ESCAPE:
                    return "test.mount"
                return ""

            devices = [
                {"path": "/dev/sdb", "size": 100},
                {"path": "/dev/sdc", "size": 100},
            ]

            with ExitStack() as stack:
                for name, value in (
                    ("MOUNT_ROOT", mount_root),
                    ("FSTAB", fstab),
                    ("MDADM_CONF", mdadm_conf),
                ):
                    stack.enter_context(patch.object(agent, name, value))

                for name in (
                    "ensure_mdadm_available",
                    "ensure_raid_kernel_support",
                    "cleanup_stale_md_device_nodes",
                    "_write_mdadm_array_config",
                ):
                    stack.enter_context(patch.object(agent, name))

                stack.enter_context(patch.object(
                    agent, "validate_raid_spec",
                    return_value=("raid1", "data", devices),
                ))
                stack.enter_context(patch.object(
                    agent, "resolve_raid_device", return_value="/dev/md127"
                ))
                stack.enter_context(patch.object(agent, "command", side_effect=fake_command))
                stack.enter_context(patch("os.path.isfile", return_value=True))
                stack.enter_context(patch("os.path.exists", return_value=False))
                stack.enter_context(patch("os.access", return_value=True))

                result = agent.create_raid_array({
                    "level": "raid1",
                    "name": "data",
                    "confirm": "CREATE RAID1 data",
                })

            mkfs = next(args for args in calls if args[0] == agent.MKFS_EXT4)
            blkid = next(args for args in calls if args[0] == agent.BLKID)

            self.assertEqual(mkfs[-1], "/dev/md127")
            self.assertEqual(blkid[-1], "/dev/md127")
            self.assertEqual(result["device"], "/dev/md127")
            self.assertEqual(result["uuid"], filesystem_uuid)


class MountSourceValidationTests(unittest.TestCase):
    def test_accepts_duplicate_mount_records_for_the_same_raid_device(self):
        def canonical(path):
            return "/dev/md127" if path in {"/dev/md127", "/dev/md/smbkdv:data"} else path

        with patch.object(agent, "command", return_value="/dev/md127\n/dev/md127") as run:
            with patch.object(agent, "canonical", side_effect=canonical):
                self.assertTrue(agent._mountpoint_matches_device(
                    "/mnt/smb-manager/test-uuid", "/dev/md/smbkdv:data"
                ))

        run.assert_called_once_with(
            [
                agent.FINDMNT, "-n", "-o", "SOURCE",
                "--mountpoint", "/mnt/smb-manager/test-uuid",
            ],
            timeout=10,
        )

    def test_rejects_duplicate_mount_records_with_a_different_device(self):
        def canonical(path):
            return "/dev/md127" if path in {"/dev/md127", "/dev/md/smbkdv:data"} else path

        with patch.object(
            agent, "command", return_value="/dev/md127\n/dev/sdc"
        ):
            with patch.object(agent, "canonical", side_effect=canonical):
                self.assertFalse(agent._mountpoint_matches_device(
                    "/mnt/smb-manager/test-uuid", "/dev/md/smbkdv:data"
                ))

    def test_rejects_missing_mount_source(self):
        with patch.object(agent, "command", return_value=""):
            self.assertFalse(agent._mountpoint_matches_device(
                "/mnt/smb-manager/test-uuid", "/dev/md127"
            ))

    def test_strips_filesystem_subdirectory_from_each_source(self):
        with patch.object(
            agent, "command",
            return_value="/dev/md127[/subdir]\n/dev/md127[/other]",
        ):
            with patch.object(agent, "canonical", return_value="/dev/md127"):
                self.assertTrue(agent._mountpoint_matches_device(
                    "/mnt/smb-manager/test-uuid", "/dev/md127"
                ))


class RaidManagementCommandTests(unittest.TestCase):
    def test_builds_online_replace_command_without_stopping_array(self):
        args = agent.build_mdadm_replace_args(
            "/dev/md/data", "/dev/sdb", "/dev/sdd"
        )
        self.assertEqual(
            args,
            [
                agent.MDADM, "--manage", "/dev/md/data",
                "--replace", "/dev/sdb", "--with", "/dev/sdd",
            ],
        )
        self.assertNotIn("--stop", args)
        self.assertNotIn("--fail", args)

    def test_online_replace_adds_spare_before_replacing_active_member(self):
        self.assertEqual(
            agent.build_mdadm_online_replace_commands(
                "/dev/md/data", "/dev/sdb", "/dev/sdd"
            ),
            [
                [agent.MDADM, "--manage", "/dev/md/data", "--add", "/dev/sdd"],
                [agent.MDADM, "--manage", "/dev/md/data", "--replace", "/dev/sdb", "--with", "/dev/sdd"],
            ],
        )

    def test_builds_add_command_for_missing_degraded_member(self):
        self.assertEqual(
            agent.build_mdadm_add_args("/dev/md/data", "/dev/sdd"),
            [agent.MDADM, "--manage", "/dev/md/data", "--add", "/dev/sdd"],
        )

    def test_mount_registration_adds_only_managed_entry(self):
        entry = "UUID=12345678-1234-1234-1234-123456789abc /mnt/smb-manager/12345678-1234-1234-1234-123456789abc ext4 noauto,nofail,x-systemd.device-timeout=30 0 2"
        original = ["# keep this comment", "UUID=root / ext4 defaults 0 1"]
        updated = agent._replace_fstab_lines(original, entry, False)
        self.assertEqual(updated, original + [entry])

    def test_unmount_registration_removes_exact_managed_entry(self):
        entry = "UUID=12345678-1234-1234-1234-123456789abc /mnt/smb-manager/12345678-1234-1234-1234-123456789abc ext4 noauto,nofail,x-systemd.device-timeout=30 0 2"
        original = ["# keep this comment", "UUID=root / ext4 defaults 0 1", entry]
        updated = agent._replace_fstab_lines(original, entry, True)
        self.assertEqual(updated, original[:2])

    def test_unmount_refuses_modified_fstab_entry(self):
        entry = "UUID=12345678-1234-1234-1234-123456789abc /mnt/smb-manager/12345678-1234-1234-1234-123456789abc ext4 noauto,nofail,x-systemd.device-timeout=30 0 2"
        changed = entry.replace("noauto", "defaults")
        with self.assertRaisesRegex(agent.AgentError, "exactly one managed RAID"):
            agent._replace_fstab_lines([changed], entry, True)

    def test_mount_refuses_conflicting_uuid_or_mountpoint(self):
        entry = "UUID=12345678-1234-1234-1234-123456789abc /mnt/smb-manager/12345678-1234-1234-1234-123456789abc ext4 noauto,nofail,x-systemd.device-timeout=30 0 2"
        changed = entry.replace("noauto", "defaults")
        with self.assertRaisesRegex(agent.AgentError, "Conflicting fstab"):
            agent._replace_fstab_lines([changed], entry, False)



class FstabFileWriteTests(unittest.TestCase):
    def test_write_fstab_lines_uses_real_newline_bytes(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            fstab = Path(tmp) / "fstab"
            fstab.write_text(
                "UUID=root / ext4 defaults 0 1\n",
                encoding="utf-8",
            )

            with patch.object(agent, "FSTAB", fstab):
                agent._write_fstab_lines([
                    "# test comment",
                    "UUID=root / ext4 defaults 0 1",
                ])

            actual = fstab.read_bytes()
            expected = (
                b"# test comment\n"
                b"UUID=root / ext4 defaults 0 1\n"
            )

            self.assertEqual(actual, expected)
            self.assertNotIn(b"\\n", actual)


if __name__ == "__main__":
    unittest.main()


class MdadmExportMemberParserTests(unittest.TestCase):
    def test_parses_members_named_by_kernel_device(self):
        values = {
            "MD_DEVICES": "2",
            "MD_DEVICE_dev_sdc_DEV": "/dev/sdc",
            "MD_DEVICE_dev_sdc_ROLE": "1",
            "MD_DEVICE_dev_sdb_DEV": "/dev/sdb",
            "MD_DEVICE_dev_sdb_ROLE": "0",
        }

        members = agent.parse_mdadm_export_members(values, 2)

        self.assertEqual(members, [
            {"device": "/dev/sdb", "role": "0", "state": "active sync"},
            {"device": "/dev/sdc", "role": "1", "state": "active sync"},
        ])

    def test_preserves_missing_member_slot(self):
        values = {
            "MD_DEVICE_dev_sdb_DEV": "/dev/sdb",
            "MD_DEVICE_dev_sdb_ROLE": "0",
        }

        members = agent.parse_mdadm_export_members(values, 2)

        self.assertEqual(members[0]["device"], "/dev/sdb")
        self.assertEqual(members[1], {
            "device": "",
            "role": "1",
            "state": "missing",
        })

    def test_rejects_unsafe_member_path(self):
        values = {
            "MD_DEVICE_dev_sdb_DEV": "/dev/../etc/passwd",
            "MD_DEVICE_dev_sdb_ROLE": "0",
        }

        members = agent.parse_mdadm_export_members(values, 2)

        self.assertEqual(members[0]["device"], "")
        self.assertEqual(members[0]["state"], "missing")
