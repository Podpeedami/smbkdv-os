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


if __name__ == "__main__":
    unittest.main()
