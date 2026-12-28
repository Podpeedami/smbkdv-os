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
IDENTITY_NAMESPACE = {"os": os, "Path": Path}
exec(
    compile(ast.Module(body=[IDENTITY_FUNCTION], type_ignores=[]), str(SOURCE), "exec"),
    IDENTITY_NAMESPACE,
)
managed_raid_device_matches = IDENTITY_NAMESPACE["managed_raid_device_matches"]


class ManagedRaidDeviceIdentityTests(unittest.TestCase):
    def test_accepts_legacy_mdadm_alias_for_same_device(self):
        realpaths = {
            "/dev/md/smbkdv:data": "/dev/md127",
            "/dev/md127": "/dev/md127",
        }
        with mock.patch("os.path.realpath", side_effect=lambda path: realpaths[path]):
            self.assertTrue(managed_raid_device_matches(
                "/dev/md/smbkdv:data", "/dev/md127"
            ))

    def test_rejects_different_devices(self):
        with mock.patch("os.path.realpath", side_effect=lambda path: path):
            self.assertFalse(managed_raid_device_matches("/dev/md126", "/dev/md127"))

    def test_rejects_paths_outside_dev_or_with_traversal(self):
        self.assertFalse(managed_raid_device_matches("/etc/passwd", "/dev/md127"))
        self.assertFalse(managed_raid_device_matches("/dev/../etc/passwd", "/dev/md127"))
        self.assertFalse(managed_raid_device_matches(None, "/dev/md127"))


if __name__ == "__main__":
    unittest.main()
