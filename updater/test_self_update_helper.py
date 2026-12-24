import importlib.util
import tempfile
import unittest
from pathlib import Path


HELPER_PATH = Path(__file__).with_name("self_update_helper.py")
SPEC = importlib.util.spec_from_file_location("smbkdv_self_update_helper", HELPER_PATH)
HELPER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HELPER)


class SelfUpdateHelperTests(unittest.TestCase):
    def test_exact_updater_destinations_are_allowlisted(self):
        self.assertEqual(
            HELPER.safe_destination("updater/daemon.py"),
            "opt/smbkdv-updater/updater/daemon.py",
        )

    def test_dashboard_assets_are_confined_to_asset_directory(self):
        self.assertEqual(
            HELPER.safe_destination("dashboard/smb-manager-ui/assets/app.js"),
            "opt/smbkdv-dashboard/smb-manager-ui/assets/app.js",
        )

    def test_unknown_and_traversal_paths_are_rejected(self):
        for name in ("../../etc/passwd", "updater/../../etc/passwd", "random/file"):
            with self.subTest(name=name):
                with self.assertRaises(HELPER.HelperError):
                    HELPER.safe_destination(name)

    def test_payload_with_updater_requires_all_modules(self):
        with tempfile.TemporaryDirectory() as temporary:
            payload = Path(temporary)
            (payload / "updater").mkdir()
            (payload / "updater/daemon.py").write_text("# daemon")
            with self.assertRaisesRegex(HELPER.HelperError, "all updater modules"):
                HELPER.collect_payload(payload)

    def test_payload_rejects_symlink_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            payload = Path(temporary)
            (payload / "dashboard").mkdir()
            target = payload / "dashboard/server.py"
            target.symlink_to("/etc/passwd")
            with self.assertRaises(HELPER.HelperError):
                HELPER.collect_payload(payload)


if __name__ == "__main__":
    unittest.main()
