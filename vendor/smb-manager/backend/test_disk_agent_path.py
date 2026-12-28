#!/usr/bin/env python3
"""Regression tests for SMB Manager host disk-agent HTTP routes."""
import ast
import os
import unittest
from pathlib import Path
from unittest import mock


SOURCE = Path(__file__).parent / "app" / "main.py"
TREE = ast.parse(SOURCE.read_text(encoding="utf-8"))
FUNCTION = next(
    node for node in TREE.body
    if isinstance(node, ast.FunctionDef)
    and node.name == "disk_agent_request_path"
)
NAMESPACE = {}
exec(compile(ast.Module(body=[FUNCTION], type_ignores=[]), str(SOURCE), "exec"), NAMESPACE)
disk_agent_request_path = NAMESPACE["disk_agent_request_path"]


class DiskAgentRouteTests(unittest.TestCase):
    def test_raid_create_uses_host_agent_raid_route(self):
        self.assertEqual(disk_agent_request_path("raid/create"), "/v1/raid/create")

    def test_disk_operations_keep_disks_prefix(self):
        self.assertEqual(disk_agent_request_path("mount-existing"), "/v1/disks/mount-existing")
        self.assertEqual(disk_agent_request_path("unmount"), "/v1/disks/unmount")


IDENTITY_FUNCTION = next(
    node for node in TREE.body
    if isinstance(node, ast.FunctionDef)
    and node.name == "managed_raid_device_matches"
)
import re
IDENTITY_NAMESPACE = {"os": os, "Path": Path, "re": re}
exec(
    compile(ast.Module(body=[IDENTITY_FUNCTION], type_ignores=[]), str(SOURCE), "exec"),
    IDENTITY_NAMESPACE,
)
managed_raid_device_matches = IDENTITY_NAMESPACE["managed_raid_device_matches"]


class ManagedRaidDeviceIdentityTests(unittest.TestCase):
    UUID = "b273ee32-178b-4ab2-be4b-457fe6b3af95"

    def setUp(self):
        self.arrays = [{"device": "/dev/md127", "uuid": self.UUID}]

    def test_accepts_stale_registered_path_when_live_uuid_matches(self):
        realpaths = {"/dev/md/data": "/dev/md/data", "/dev/md127": "/dev/md127"}
        with mock.patch("os.path.realpath", side_effect=lambda path: realpaths[path]):
            self.assertTrue(managed_raid_device_matches(
                "/dev/md/data", "/dev/md127", self.UUID, self.arrays
            ))

    def test_accepts_mdadm_alias_for_current_inventory_device(self):
        realpaths = {
            "/dev/md/smbkdv:data": "/dev/md127",
            "/dev/md127": "/dev/md127",
        }
        with mock.patch("os.path.realpath", side_effect=lambda path: realpaths[path]):
            self.assertTrue(managed_raid_device_matches(
                "/dev/md/data", "/dev/md/smbkdv:data", self.UUID, self.arrays
            ))

    def test_rejects_wrong_filesystem_uuid(self):
        self.assertFalse(managed_raid_device_matches(
            "/dev/md/data", "/dev/md127",
            "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", self.arrays
        ))

    def test_rejects_device_missing_from_live_inventory(self):
        self.assertFalse(managed_raid_device_matches(
            "/dev/md/data", "/dev/md126", self.UUID, self.arrays
        ))

    def test_rejects_ambiguous_inventory_identity(self):
        ambiguous = self.arrays + [{"device": "/dev/md127", "uuid": self.UUID}]
        self.assertFalse(managed_raid_device_matches(
            "/dev/md/data", "/dev/md127", self.UUID, ambiguous
        ))

    def test_rejects_invalid_paths_and_inventory(self):
        self.assertFalse(managed_raid_device_matches(
            "/etc/passwd", "/dev/md127", self.UUID, self.arrays
        ))
        self.assertFalse(managed_raid_device_matches(
            "/dev/../etc/passwd", "/dev/md127", self.UUID, self.arrays
        ))
        self.assertFalse(managed_raid_device_matches(
            None, "/dev/md127", self.UUID, self.arrays
        ))
        self.assertFalse(managed_raid_device_matches(
            "/dev/md/data", "/dev/md127", self.UUID, None
        ))


if __name__ == "__main__":
    unittest.main()
