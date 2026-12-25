#!/usr/bin/env python3
"""Regression tests for SMB Manager host disk-agent HTTP routes."""
import ast
import unittest
from pathlib import Path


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


if __name__ == "__main__":
    unittest.main()
