import tempfile
import unittest
from unittest.mock import patch

from pathlib import Path

from updater.apply import ApplyError, apply_update


class ApplySecurityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.staging = self.base / "staging"
        self.root = self.base / "installed"
        self.backup = self.base / "backup"

        self.staging.mkdir()
        self.root.mkdir()

        source = self.staging / "dashboard/server.py"
        source.parent.mkdir()
        source.write_text("NEW", encoding="utf-8")

        self.destination = self.root / "opt/smbkdv-dashboard/server.py"
        self.destination.parent.mkdir(parents=True)
        self.destination.write_text("OLD", encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def run_update(self, restart=None):
        return apply_update(
            self.staging,
            self.root,
            self.backup,
            restart_services=restart or (lambda services: None),
            health_check=lambda: True,
        )

    def test_rejects_symlink_in_staging(self):
        target = self.base / "outside"
        target.write_text("OUTSIDE", encoding="utf-8")
        link = self.staging / "dashboard/evil.py"
        link.symlink_to(target)

        with self.assertRaises(ApplyError):
            self.run_update()

        self.assertEqual(self.destination.read_text(), "OLD")
        self.assertEqual(target.read_text(), "OUTSIDE")

    def test_rejects_symlink_install_parent(self):
        outside = self.base / "outside"
        outside.mkdir()

        dashboard = self.root / "opt/smbkdv-dashboard"
        (dashboard / "server.py").unlink()
        dashboard.rmdir()
        dashboard.symlink_to(outside, target_is_directory=True)

        with self.assertRaises(ApplyError):
            self.run_update()

        self.assertFalse((outside / "server.py").exists())

    def test_rejects_nonempty_backup_directory(self):
        self.backup.mkdir()
        marker = self.backup / "keep.txt"
        marker.write_text("KEEP", encoding="utf-8")

        with self.assertRaises(ApplyError):
            self.run_update()

        self.assertEqual(marker.read_text(), "KEEP")
        self.assertEqual(self.destination.read_text(), "OLD")

    def test_backup_failure_cleans_partial_backup(self):
        import shutil

        second = self.staging / "dashboard/index.html"
        second.write_text("NEW PAGE", encoding="utf-8")

        old_index = self.root / "opt/smbkdv-dashboard/index.html"
        old_index.write_text("OLD PAGE", encoding="utf-8")

        original_copy = shutil.copy2
        calls = 0

        def failing_copy(source, destination):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("simulated backup failure")
            return original_copy(source, destination)

        with patch("updater.apply.shutil.copy2", side_effect=failing_copy):
            with self.assertRaises(ApplyError):
                self.run_update()

        self.assertEqual(self.destination.read_text(), "OLD")
        self.assertFalse(self.backup.exists())

    def test_rejects_backup_inside_install_root(self):
        backup_inside = self.root / "backup"

        with self.assertRaises(ApplyError):
            apply_update(
                self.staging,
                self.root,
                backup_inside,
                restart_services=lambda services: None,
                health_check=lambda: True,
            )

        self.assertEqual(self.destination.read_text(), "OLD")


if __name__ == "__main__":
    unittest.main()


class ApplyBackupLocationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "system"
        self.root.mkdir()
        self.staging = Path(self.temp.name) / "staging"
        source = self.staging / "dashboard/server.py"
        source.parent.mkdir(parents=True)
        source.write_text("NEW", encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def test_allows_dedicated_backup_directory_inside_system_root(self):
        backup = self.root / "var/lib/smbkdv-updater/backups/test"
        result = apply_update(
            self.staging,
            self.root,
            backup,
            restart_services=lambda services: None,
            health_check=lambda: True,
            allow_backup_inside_root=True,
        )
        self.assertIn("smbkdv-dashboard.service", result)

    def test_rejects_backup_inside_managed_component_even_when_enabled(self):
        backup = self.root / "opt/smbkdv-dashboard/backups"
        with self.assertRaises(ApplyError):
            apply_update(
                self.staging,
                self.root,
                backup,
                restart_services=lambda services: None,
                health_check=lambda: True,
                allow_backup_inside_root=True,
            )

    def test_default_still_rejects_backup_inside_root(self):
        backup = self.root / "var/lib/smbkdv-updater/backups/test"
        with self.assertRaises(ApplyError):
            apply_update(
                self.staging,
                self.root,
                backup,
                restart_services=lambda services: None,
                health_check=lambda: True,
            )
