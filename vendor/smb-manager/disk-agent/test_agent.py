#!/usr/bin/env python3
"""Regression tests for disk-agent inventory normalization."""
import unittest
from unittest.mock import patch

import agent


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


class RaidValidationTests(unittest.TestCase):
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



if __name__ == "__main__":
    unittest.main()
