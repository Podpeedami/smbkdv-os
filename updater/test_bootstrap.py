import importlib.util
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "smbkdv_bootstrap", Path(__file__).with_name("bootstrap.py")
)
BOOTSTRAP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BOOTSTRAP)


class BootstrapRollbackTests(unittest.TestCase):
    def test_failed_install_restores_existing_files_and_removes_new_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            package = root / "package"
            package.mkdir()
            source_existing = package / "updater/apply.py"
            source_new = package / "updater/daemon.py"
            source_existing.parent.mkdir(parents=True)
            source_existing.write_text("new apply", encoding="utf-8")
            source_new.write_text("new daemon", encoding="utf-8")

            target_existing = root / "installed/apply.py"
            target_new = root / "installed/daemon.py"
            target_existing.parent.mkdir()
            target_existing.write_text("old apply", encoding="utf-8")

            with (
                patch.object(BOOTSTRAP, "ROOT", package),
                patch.object(BOOTSTRAP, "BACKUP_ROOT", root / "backups"),
                patch.object(BOOTSTRAP, "FILES", {
                    "updater/apply.py": target_existing,
                    "updater/daemon.py": target_new,
                }),
                patch.object(BOOTSTRAP.os, "chown"),
                patch.object(BOOTSTRAP, "run", side_effect=subprocess.CalledProcessError(1, ["systemctl"])),
                patch.object(BOOTSTRAP.subprocess, "run") as systemctl,
            ):
                with self.assertRaises(subprocess.CalledProcessError):
                    BOOTSTRAP.install()

            self.assertEqual(target_existing.read_text(encoding="utf-8"), "old apply")
            self.assertFalse(target_new.exists())
            self.assertEqual(systemctl.call_count, 2)


    def test_bootstrap_atomic_copy_sets_helper_executable_mode(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "helper.py"
            source.write_text("# helper")
            source.chmod(0o644)
            target = root / "usr/libexec/smbkdv-updater-helper"

            with patch.object(BOOTSTRAP.os, "chown"):
                BOOTSTRAP._copy_atomically(source, target, 0o755)

            self.assertEqual(target.read_text(), "# helper")
            self.assertEqual(target.stat().st_mode & 0o777, 0o755)

    def test_updater_units_allow_required_atomic_write_paths(self):
        systemd = Path(__file__).resolve().parent.parent / "systemd"
        updater = (systemd / "smbkdv-updater.service").read_text()
        self_update = (
            systemd / "smbkdv-updater-self-update.service"
        ).read_text()

        for required in (
            "/opt/smbkdv-updater",
            "/etc/systemd/system",
            "/usr/libexec",
        ):
            with self.subTest(unit="updater", path=required):
                self.assertIn(required, updater)

        for required in ("/etc/systemd/system", "/usr/libexec"):
            with self.subTest(unit="self-update", path=required):
                self.assertIn(required, self_update)


if __name__ == "__main__":
    unittest.main()
