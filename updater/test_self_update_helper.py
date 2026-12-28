import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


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
        self.assertEqual(
            HELPER.safe_destination("updater/self_update_helper.py"),
            "usr/libexec/smbkdv-updater-helper",
        )
        self.assertEqual(
            HELPER.safe_destination("disk-agent/smb-disk-agent.service"),
            "etc/systemd/system/smb-disk-agent.service",
        )
        self.assertEqual(
            HELPER.safe_destination(
                "updater/smbkdv-updater-self-update.service"
            ),
            "etc/systemd/system/smbkdv-updater-self-update.service",
        )
        self.assertEqual(
            HELPER.safe_destination("updater/smbkdv-updater.service"),
            "etc/systemd/system/smbkdv-updater.service",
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


    def test_recovery_rolls_back_interrupted_update_and_fails_job(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "root"
            state = base / "state"
            txn = state / "self-update"
            backup = txn / "backup"
            destination = root / "opt/smbkdv-updater/updater/daemon.py"
            dashboard_destination = root / "opt/smbkdv-dashboard/server.py"
            version_file = root / "etc/smbkdv/version"
            destination.parent.mkdir(parents=True)
            dashboard_destination.parent.mkdir(parents=True)
            version_file.parent.mkdir(parents=True)
            backup.mkdir(parents=True)
            destination.write_text("new daemon")
            dashboard_destination.write_text("new dashboard")
            version_file.write_text("0.2.0\n")
            (backup / "000000.bak").write_text("old daemon")
            (backup / "000001.bak").write_text("old dashboard")
            plan_id = "a" * 32
            job_id = "b" * 32
            (state / plan_id).mkdir(parents=True)
            (state / "jobs" / job_id).mkdir(parents=True)
            (state / plan_id / "plan.json").write_text(
                '{"status":"installing"}'
            )
            (state / "jobs" / job_id / "job.json").write_text(
                '{"job_id":"' + job_id + '","status":"running"}'
            )
            journal = txn / "transaction.json"
            journal.write_text(__import__("json").dumps({
                "schema": 1,
                "phase": "applying",
                "plan_id": plan_id,
                "job_id": job_id,
                "version": "0.2.0",
                "old_version": "0.1.0\n",
                "entries": [{
                    "destination": "opt/smbkdv-updater/updater/daemon.py",
                    "backup": "000000.bak",
                    "existed": True,
                }, {
                    "destination": "opt/smbkdv-dashboard/server.py",
                    "backup": "000001.bak",
                    "existed": True,
                }],
                "services": ["smbkdv-updater.service"],
            }))
            with (
                patch.object(HELPER, "ROOT", root),
                patch.object(HELPER, "STATE", state),
                patch.object(HELPER, "TXN_DIR", txn),
                patch.object(HELPER, "JOURNAL", journal),
                patch.object(HELPER, "VERSION_FILE", version_file),
                patch.object(HELPER, "restart") as restart,
            ):
                self.assertEqual(HELPER.recover(), "rolled_back")
            self.assertEqual(destination.read_text(), "old daemon")
            self.assertEqual(dashboard_destination.read_text(), "old dashboard")
            self.assertEqual(version_file.read_text(), "0.1.0\n")
            self.assertEqual(
                __import__("json").loads((state / plan_id / "plan.json").read_text())["status"],
                "failed",
            )
            self.assertEqual(
                __import__("json").loads((state / "jobs" / job_id / "job.json").read_text())["status"],
                "failed",
            )
            restart.assert_not_called()

    def test_committed_recovery_finalizes_job_and_cleans_backup(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "state"
            txn = state / "self-update"
            backup = txn / "backup"
            backup.mkdir(parents=True)
            (backup / "000000.bak").write_text("old")
            plan_id = "c" * 32
            job_id = "d" * 32
            (state / plan_id).mkdir(parents=True)
            (state / "jobs" / job_id).mkdir(parents=True)
            (state / plan_id / "plan.json").write_text('{"status":"installing"}')
            (state / "jobs" / job_id / "job.json").write_text(
                '{"job_id":"' + job_id + '","status":"running"}'
            )
            journal = txn / "transaction.json"
            journal.write_text(__import__("json").dumps({
                "schema": 1, "phase": "committed", "plan_id": plan_id,
                "job_id": job_id, "version": "0.3.0", "entries": [], "services": [],
            }))
            with (
                patch.object(HELPER, "STATE", state),
                patch.object(HELPER, "TXN_DIR", txn),
                patch.object(HELPER, "JOURNAL", journal),
            ):
                self.assertEqual(HELPER.recover(), "committed")
            self.assertFalse(backup.exists())
            self.assertFalse(journal.exists())
            self.assertEqual(
                __import__("json").loads((state / plan_id / "plan.json").read_text())["status"],
                "installed",
            )
            self.assertEqual(
                __import__("json").loads((state / "jobs" / job_id / "job.json").read_text())["status"],
                "succeeded",
            )

    def test_cleanup_previous_transaction_removes_orphan_backup_without_consuming_request(self):
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "state"
            txn = state / "self-update"
            backup = txn / "backup"
            backup.mkdir(parents=True)
            (backup / "000000.bak").write_text("stale")
            request = state / "self-update-request.json"
            request.write_text('{"plan_id":"' + "e" * 32 + '"}')
            journal = txn / "transaction.json"
            with (
                patch.object(HELPER, "STATE", state),
                patch.object(HELPER, "TXN_DIR", txn),
                patch.object(HELPER, "JOURNAL", journal),
            ):
                HELPER.cleanup_previous_transaction()
            self.assertFalse(backup.exists())
            self.assertTrue(request.exists())

    def test_cleanup_previous_transaction_recovers_existing_journal(self):
        with tempfile.TemporaryDirectory() as temporary:
            txn = Path(temporary) / "self-update"
            txn.mkdir()
            journal = txn / "transaction.json"
            journal.write_text("{}")
            with (
                patch.object(HELPER, "TXN_DIR", txn),
                patch.object(HELPER, "JOURNAL", journal),
                patch.object(HELPER, "recover", return_value="committed") as recover,
            ):
                HELPER.cleanup_previous_transaction()
            recover.assert_called_once_with()


    def test_updater_only_install_reloads_systemd_before_restarting_updater(self):
        import json

        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "root"
            state = base / "state"
            plan_id = "a" * 32
            job_id = "b" * 32
            plan_dir = state / plan_id
            payload = plan_dir / "payload" / "updater"
            payload.mkdir(parents=True)
            for name in ("__init__.py", "updater.py", "apply.py", "daemon.py"):
                (payload / name).write_text("# updater module")
            (payload / "smbkdv-updater.service").write_text("[Service]\\n")
            (state / "jobs" / job_id).mkdir(parents=True)
            (plan_dir / "plan.json").write_text(json.dumps({
                "status": "installing", "version": "0.4.1"
            }))
            (state / "jobs" / job_id / "job.json").write_text(json.dumps({
                "job_id": job_id, "status": "running"
            }))
            txn = state / "self-update"
            journal = txn / "transaction.json"
            version_file = root / "etc/smbkdv/version"
            commands = []

            def fake_run(command, **kwargs):
                commands.append(command)
                if command == ["/usr/bin/systemctl", "restart", "smbkdv-updater.service"]:
                    self.assertEqual(
                        json.loads(journal.read_text())["phase"], "committed"
                    )
                result = type("Result", (), {"returncode": 0, "stderr": ""})()
                return result

            with (
                patch.object(HELPER, "ROOT", root),
                patch.object(HELPER, "STATE", state),
                patch.object(HELPER, "TXN_DIR", txn),
                patch.object(HELPER, "JOURNAL", journal),
                patch.object(HELPER, "VERSION_FILE", version_file),
                patch.object(HELPER, "restart") as restart,
                patch.object(HELPER.subprocess, "run", side_effect=fake_run),
            ):
                HELPER.install(plan_id, job_id, "0.4.1")

            self.assertEqual(
                commands,
                [
                    ["/usr/bin/systemctl", "daemon-reload"],
                    ["/usr/bin/systemctl", "restart", "smbkdv-updater.service"],
                ],
            )
            restart.assert_called_once_with([])
            self.assertFalse(journal.exists())
            self.assertEqual(version_file.read_text(), "0.4.1\n")

    def test_successful_install_finalizes_transaction_immediately(self):
        import json

        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "root"
            state = base / "state"
            plan_id = "1" * 32
            job_id = "2" * 32
            plan_dir = state / plan_id
            payload = plan_dir / "payload"
            (payload / "dashboard").mkdir(parents=True)
            (payload / "dashboard/server.py").write_text("new dashboard")
            (state / "jobs" / job_id).mkdir(parents=True)
            plan_dir.mkdir(parents=True, exist_ok=True)
            (plan_dir / "plan.json").write_text(json.dumps({
                "status": "installing", "version": "0.4.0"
            }))
            (state / "jobs" / job_id / "job.json").write_text(json.dumps({
                "job_id": job_id, "status": "running"
            }))
            txn = state / "self-update"
            journal = txn / "transaction.json"
            version_file = root / "etc/smbkdv/version"
            with (
                patch.object(HELPER, "ROOT", root),
                patch.object(HELPER, "STATE", state),
                patch.object(HELPER, "TXN_DIR", txn),
                patch.object(HELPER, "JOURNAL", journal),
                patch.object(HELPER, "VERSION_FILE", version_file),
                patch.object(HELPER, "restart"),
                patch.object(HELPER, "recover", wraps=HELPER.recover) as recover,
            ):
                HELPER.install(plan_id, job_id, "0.4.0")
            recover.assert_called_once_with()
            self.assertFalse(journal.exists())
            self.assertFalse((txn / "backup").exists())
            self.assertEqual(version_file.read_text(), "0.4.0\n")


    def test_atomic_copy_keeps_helper_executable_even_if_source_is_not(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.py"
            source.write_text("# helper")
            source.chmod(0o644)

            with patch.object(HELPER, "ROOT", root):
                destination = root / "usr/libexec/smbkdv-updater-helper"
                HELPER.atomic_copy(source, destination)

            self.assertEqual(destination.read_text(), "# helper")
            self.assertEqual(destination.stat().st_mode & 0o777, 0o755)

    def test_atomic_copy_keeps_regular_non_executable_files_non_executable(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.py"
            source.write_text("# module")
            source.chmod(0o644)
            destination = root / "opt/example/module.py"

            with patch.object(HELPER, "ROOT", root):
                HELPER.atomic_copy(source, destination)

            self.assertEqual(destination.stat().st_mode & 0o777, 0o644)


if __name__ == "__main__":
    unittest.main()
