import importlib.util
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).with_name("prepare-host.py")
SPEC = importlib.util.spec_from_file_location("prepare_host", SCRIPT)
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)


class DataRootTests(unittest.TestCase):
    def test_creates_data_root_with_traverse_only_permissions(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "samba"

            with patch.object(module, "DATA_ROOT", target):
                module.ensure_data_root()

            self.assertTrue(target.is_dir())
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o711)

    def test_rejects_filesystem_root(self):
        with patch.object(module, "DATA_ROOT", Path("/")):
            with self.assertRaises(SystemExit):
                module.ensure_data_root()

    def test_rejects_symlink(self):
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "samba"
            target.symlink_to(Path(temp), target_is_directory=True)

            with patch.object(module, "DATA_ROOT", target):
                with self.assertRaises(SystemExit):
                    module.ensure_data_root()

    def test_prepare_service_uses_native_data_root(self):
        unit = SCRIPT.parents[1] / "systemd" / "smb-manager-prepare.service"
        content = unit.read_text()
        self.assertIn("Environment=DATA_ROOT=/mnt/samba", content)


class HomesSectionTests(unittest.TestCase):
    def test_removes_homes_section_and_its_settings(self):
        source = [
            "[global]",
            "workgroup = WORKGROUP",
            "[homes]",
            "comment = Home Directories",
            "browseable = no",
            "valid users = %S",
            "[media]",
            "path = /mnt/samba/media",
        ]

        result = module.without_homes_section(source)

        self.assertEqual(result, [
            "[global]",
            "workgroup = WORKGROUP",
            "[media]",
            "path = /mnt/samba/media",
        ])

    def test_preserves_other_sections_and_global_settings(self):
        source = [
            "[global]",
            "map to guest = Bad User",
            "[homes]",
            "browseable = no",
            "[public]",
            "path = /mnt/samba/public",
            "[private]",
            "path = /mnt/samba/private",
        ]

        result = module.without_homes_section(source)

        self.assertIn("map to guest = Bad User", result)
        self.assertIn("[public]", result)
        self.assertIn("[private]", result)
        self.assertNotIn("[homes]", result)
        self.assertNotIn("browseable = no", result)


class RuntimeDirectoryTests(unittest.TestCase):
    def test_sets_samba_runtime_directory_permissions(self):
        with tempfile.TemporaryDirectory() as temp:
            run_dir = Path(temp) / "run" / "samba"
            private_dir = Path(temp) / "private"

            module.ensure_runtime_directories(run_dir, private_dir)

            self.assertEqual(stat.S_IMODE(run_dir.stat().st_mode), 0o755)
            self.assertEqual(stat.S_IMODE(private_dir.stat().st_mode), 0o700)

if __name__ == "__main__":
    unittest.main()
