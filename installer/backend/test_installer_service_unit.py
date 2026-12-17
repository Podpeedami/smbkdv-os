import unittest
from pathlib import Path


class InstallerServiceUnitTests(unittest.TestCase):
    def test_install_executor_allows_apt_sandbox_uid_transition(self):
        unit = Path(__file__).parents[1] / "live-build/includes.chroot/etc/systemd/system/smbkdv-installer-install.service"
        content = unit.read_text(encoding="utf-8")
        self.assertIn("NoNewPrivileges=false", content)
        self.assertNotIn("NoNewPrivileges=true", content)
        capabilities = next(
            line for line in content.splitlines()
            if line.startswith("CapabilityBoundingSet=")
        )
        self.assertIn("CAP_SETUID", capabilities)
        self.assertIn("CAP_SETGID", capabilities)

    def test_install_executor_allows_node_v8_jit_in_target_chroot(self):
        unit = Path(__file__).parents[1] / "live-build/includes.chroot/etc/systemd/system/smbkdv-installer-install.service"
        content = unit.read_text(encoding="utf-8")
        self.assertNotIn("MemoryDenyWriteExecute=true", content)


if __name__ == "__main__":
    unittest.main()
