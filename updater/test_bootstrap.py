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


if __name__ == "__main__":
    unittest.main()
