"""Regression tests for the updater recovery systemd unit."""
from pathlib import Path
import unittest


class UpdaterRecoveryUnitTests(unittest.TestCase):
    def test_recovery_service_creates_state_directory_before_sandbox_setup(self):
        unit = (
            Path(__file__).parents[1]
            / "systemd"
            / "smbkdv-updater-recovery.service"
        )
        source = unit.read_text(encoding="utf-8")

        self.assertIn("StateDirectory=smbkdv-updater", source)
        self.assertIn("StateDirectoryMode=0700", source)
        self.assertIn(
            "ReadWritePaths=/var/lib/smbkdv-updater",
            source,
        )
        self.assertIn("Before=smbkdv-updater.service", source)

    def test_updater_and_dashboard_have_no_circular_startup_ordering(self):
        root = Path(__file__).parents[1] / "systemd"
        updater = (root / "smbkdv-updater.service").read_text(encoding="utf-8")
        dashboard = (root / "smbkdv-dashboard.service").read_text(encoding="utf-8")
        self.assertNotIn("Before=smbkdv-dashboard.service", updater)
        self.assertNotIn("smbkdv-updater.service", dashboard.split("[Service]", 1)[0])


if __name__ == "__main__":
    unittest.main()
