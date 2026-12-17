#!/usr/bin/env python3
"""Regression tests for disk-agent inventory normalization."""
import unittest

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


if __name__ == "__main__":
    unittest.main()
