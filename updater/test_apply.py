import tempfile
import unittest

from pathlib import Path

from updater.apply import ApplyError, apply_update


class ApplyUpdateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.staging = self.base / "staging"
        self.root = self.base / "installed"
        self.backup = self.base / "backup"

        self.staging.mkdir()
        self.root.mkdir()

        self.old_file = self.root / "opt/smbkdv-dashboard/server.py"
        self.old_file.parent.mkdir(parents=True)
        self.old_file.write_text("OLD VERSION", encoding="utf-8")

        self.new_file = self.staging / "dashboard/server.py"
        self.new_file.parent.mkdir(parents=True)
        self.new_file.write_text("NEW VERSION", encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def test_successful_update(self):
        restarted = []

        result = apply_update(
            self.staging,
            self.root,
            self.backup,
            restart_services=lambda services: restarted.extend(services),
            health_check=lambda: True,
        )

        self.assertEqual(self.old_file.read_text(), "NEW VERSION")
        self.assertIn("smbkdv-dashboard.service", result)
        self.assertEqual(restarted, result)

        saved = self.backup / "opt/smbkdv-dashboard/server.py"
        self.assertEqual(saved.read_text(), "OLD VERSION")

    def test_reports_transaction_progress(self):
        events = []
        apply_update(
            self.staging,
            self.root,
            self.backup,
            restart_services=lambda services: None,
            health_check=lambda: True,
            progress_callback=lambda phase, percent, message: events.append(
                (phase, percent, message)
            ),
        )
        self.assertEqual(
            [event[0] for event in events],
            ["applying", "restarting", "health_check", "completed"],
        )
        self.assertEqual(events[-1][1], 100)

    def test_progress_callback_failure_does_not_abort_update(self):
        def broken_progress(*args):
            raise RuntimeError("progress storage unavailable")

        apply_update(
            self.staging,
            self.root,
            self.backup,
            restart_services=lambda services: None,
            health_check=lambda: True,
            progress_callback=broken_progress,
        )
        self.assertEqual(self.old_file.read_text(), "NEW VERSION")

    def test_updater_module_is_installed_without_restarting_its_own_service(self):
        source = self.staging / "updater/daemon.py"
        source.parent.mkdir(parents=True)
        source.write_text("NEW UPDATER", encoding="utf-8")

        installed = self.root / "opt/smbkdv-updater/updater/daemon.py"
        installed.parent.mkdir(parents=True)
        installed.write_text("OLD UPDATER", encoding="utf-8")

        restarted = []
        services = apply_update(
            self.staging,
            self.root,
            self.backup,
            restart_services=lambda items: restarted.extend(items),
            health_check=lambda: True,
        )

        self.assertEqual(installed.read_text(encoding="utf-8"), "NEW UPDATER")
        self.assertEqual(services, ["smbkdv-dashboard.service"])
        self.assertEqual(restarted, ["smbkdv-dashboard.service"])
        self.assertNotIn("smbkdv-updater.service", services)
        self.assertEqual(
            (self.backup / "opt/smbkdv-updater/updater/daemon.py").read_text(
                encoding="utf-8"
            ),
            "OLD UPDATER",
        )

    def test_rejects_unapproved_file(self):
        forbidden = self.staging / "etc/sudoers"
        forbidden.parent.mkdir()
        forbidden.write_text("FORBIDDEN", encoding="utf-8")

        with self.assertRaises(ApplyError):
            apply_update(
                self.staging,
                self.root,
                self.backup,
                restart_services=lambda services: None,
                health_check=lambda: True,
            )

        self.assertEqual(self.old_file.read_text(), "OLD VERSION")

    def test_restart_failure_rolls_back(self):
        new_path = self.staging / "dashboard/index.html"
        new_path.write_text("NEW PAGE", encoding="utf-8")

        calls = []

        def restart(services):
            calls.append(list(services))
            if len(calls) == 1:
                raise RuntimeError("simulated restart failure")

        with self.assertRaises(ApplyError):
            apply_update(
                self.staging,
                self.root,
                self.backup,
                restart_services=restart,
                health_check=lambda: True,
            )

        self.assertEqual(self.old_file.read_text(), "OLD VERSION")
        self.assertFalse(
            (self.root / "opt/smbkdv-dashboard/index.html").exists()
        )
        self.assertEqual(len(calls), 2)

    def test_health_failure_rolls_back(self):
        with self.assertRaises(ApplyError):
            apply_update(
                self.staging,
                self.root,
                self.backup,
                restart_services=lambda services: None,
                health_check=lambda: False,
            )

        self.assertEqual(self.old_file.read_text(), "OLD VERSION")

    def test_commit_callback_runs_after_successful_health_check(self):
        calls = []

        def health_check():
            calls.append("health")
            return True

        def commit():
            calls.append("commit")

        apply_update(
            self.staging,
            self.root,
            self.backup,
            restart_services=lambda services: calls.append("restart"),
            health_check=health_check,
            commit_callback=commit,
        )

        self.assertEqual(calls, ["restart", "health", "commit"])
        self.assertEqual(self.old_file.read_text(), "NEW VERSION")

    def test_commit_callback_failure_rolls_back(self):
        restart_calls = []

        def restart(services):
            restart_calls.append(list(services))

        def commit():
            raise RuntimeError("simulated version commit failure")

        with self.assertRaisesRegex(
            ApplyError, "simulated version commit failure"
        ):
            apply_update(
                self.staging,
                self.root,
                self.backup,
                restart_services=restart,
                health_check=lambda: True,
                commit_callback=commit,
            )

        self.assertEqual(self.old_file.read_text(), "OLD VERSION")
        self.assertEqual(len(restart_calls), 2)
        self.assertFalse(
            (self.root / "opt/smbkdv-dashboard/server.py").read_text()
            == "NEW VERSION"
        )

    def test_new_frontend_asset_is_installed(self):
        asset = self.staging / (
            "dashboard/smb-manager-ui/assets/index-test.js"
        )
        asset.parent.mkdir(parents=True)
        asset.write_text("console.log('new')", encoding="utf-8")

        apply_update(
            self.staging,
            self.root,
            self.backup,
            restart_services=lambda services: None,
            health_check=lambda: True,
        )

        installed = (
            self.root
            / "opt/smbkdv-dashboard/smb-manager-ui/assets/index-test.js"
        )
        self.assertEqual(installed.read_text(), "console.log('new')")



    def test_smb_manager_backend_is_installed_and_restarted(self):
        backend = self.staging / "smb-manager/backend/app/main.py"
        backend.parent.mkdir(parents=True)
        backend.write_text("NEW SMB BACKEND", encoding="utf-8")

        installed = self.root / "opt/smb-manager/backend/app/main.py"
        installed.parent.mkdir(parents=True)
        installed.write_text("OLD SMB BACKEND", encoding="utf-8")

        restarted = []
        result = apply_update(
            self.staging,
            self.root,
            self.backup,
            restart_services=lambda services: restarted.extend(services),
            health_check=lambda: True,
        )

        self.assertEqual(installed.read_text(), "NEW SMB BACKEND")
        self.assertEqual(
            (self.backup / "opt/smb-manager/backend/app/main.py").read_text(),
            "OLD SMB BACKEND",
        )
        self.assertIn("smb-manager.service", result)
        self.assertIn("smb-manager.service", restarted)


    def test_disk_agent_systemd_unit_is_installed_backed_up_and_restarted(self):
        unit = self.staging / "disk-agent/smb-disk-agent.service"
        unit.parent.mkdir(parents=True)
        unit.write_text(
            "[Service]\nRuntimeDirectory=smb-disk-agent mdadm\n"
            "CapabilityBoundingSet=CAP_SYS_ADMIN CAP_MKNOD\n",
            encoding="utf-8",
        )

        installed = self.root / "etc/systemd/system/smb-disk-agent.service"
        installed.parent.mkdir(parents=True)
        installed.write_text("[Service]\nOLD UNIT\n", encoding="utf-8")

        restarted = []
        services = apply_update(
            self.staging, self.root, self.backup,
            restart_services=lambda items: restarted.extend(items),
            health_check=lambda: True,
        )

        self.assertIn("RuntimeDirectory=smb-disk-agent mdadm", installed.read_text())
        self.assertIn("CAP_MKNOD", installed.read_text())
        self.assertEqual(
            (self.backup / "etc/systemd/system/smb-disk-agent.service").read_text(),
            "[Service]\nOLD UNIT\n",
        )
        self.assertIn("smb-disk-agent.service", services)
        self.assertIn("smb-disk-agent.service", restarted)

    def test_self_update_systemd_unit_is_installed_and_backed_up(self):
        unit = self.staging / "updater/smbkdv-updater-self-update.service"
        unit.parent.mkdir(parents=True)
        unit.write_text("[Service]\\nNEW UNIT\\n", encoding="utf-8")

        installed = self.root / "etc/systemd/system/smbkdv-updater-self-update.service"
        installed.parent.mkdir(parents=True)
        installed.write_text("[Service]\\nOLD UNIT\\n", encoding="utf-8")

        services = apply_update(
            self.staging, self.root, self.backup,
            restart_services=lambda items: None,
            health_check=lambda: True,
        )

        self.assertEqual(installed.read_text(), "[Service]\\nNEW UNIT\\n")
        self.assertEqual(
            (self.backup / "etc/systemd/system/smbkdv-updater-self-update.service").read_text(),
            "[Service]\\nOLD UNIT\\n",
        )
        self.assertNotIn("smbkdv-updater-self-update.service", services)


    def test_main_updater_unit_is_installed_and_backed_up(self):
        unit = self.staging / "updater/smbkdv-updater.service"
        unit.parent.mkdir(parents=True)
        unit.write_text("[Service]\\nNEW UNIT\\n", encoding="utf-8")

        installed = self.root / "etc/systemd/system/smbkdv-updater.service"
        installed.parent.mkdir(parents=True)
        installed.write_text("[Service]\\nOLD UNIT\\n", encoding="utf-8")

        apply_update(
            self.staging, self.root, self.backup,
            restart_services=lambda items: None,
            health_check=lambda: True,
        )

        self.assertEqual(installed.read_text(), "[Service]\\nNEW UNIT\\n")
        self.assertEqual(
            (self.backup / "etc/systemd/system/smbkdv-updater.service").read_text(),
            "[Service]\\nOLD UNIT\\n",
        )


    def test_disk_agent_unit_is_rolled_back_when_health_check_fails(self):
        unit = self.staging / "disk-agent/smb-disk-agent.service"
        unit.parent.mkdir(parents=True)
        unit.write_text("[Service]\nNEW UNIT\n", encoding="utf-8")

        installed = self.root / "etc/systemd/system/smb-disk-agent.service"
        installed.parent.mkdir(parents=True)
        installed.write_text("[Service]\nOLD UNIT\n", encoding="utf-8")

        with self.assertRaises(ApplyError):
            apply_update(
                self.staging, self.root, self.backup,
                restart_services=lambda items: None,
                health_check=lambda: False,
            )

        self.assertEqual(installed.read_text(), "[Service]\nOLD UNIT\n")
if __name__ == "__main__":
    unittest.main()
