import unittest

from disk_guard import DiskIdentity
from execution_contract import (
    INSTALL_STAGES,
    InstallAuthorizationError,
    InstallIdentityChanged,
    run_staged_contract,
)


class ExecutionContractTests(unittest.TestCase):
    def setUp(self):
        self.identity = DiskIdentity(
            path="/dev/sdb",
            size_bytes=20_000_000_000,
            model="QEMU HARDDISK",
            serial="SAFE-SERIAL-001",
            wwn="",
            major_minor="8:16",
        )

    def test_requires_explicit_confirmation_before_any_callback(self):
        calls = []
        with self.assertRaises(InstallAuthorizationError):
            run_staged_contract(
                self.identity,
                confirmed=False,
                revalidate=lambda: calls.append("revalidate") or self.identity,
                stage_runner=lambda stage, disk: calls.append(stage),
            )
        self.assertEqual(calls, [])

    def test_revalidates_before_every_stage(self):
        events = []
        completed = run_staged_contract(
            self.identity,
            confirmed=True,
            revalidate=lambda: events.append("check") or self.identity,
            stage_runner=lambda stage, disk: events.append(stage),
        )
        self.assertEqual(completed, INSTALL_STAGES)
        self.assertEqual(events, [
            event
            for stage in INSTALL_STAGES
            for event in ("check", stage)
        ])

    def test_identity_change_stops_before_running_that_stage(self):
        checks = 0
        stages = []

        def revalidate():
            nonlocal checks
            checks += 1
            if checks == 3:
                return DiskIdentity(
                    path="/dev/sdb",
                    size_bytes=21_000_000_000,
                    model="QEMU HARDDISK",
                    serial="SAFE-SERIAL-001",
                    wwn="",
                    major_minor="8:16",
                )
            return self.identity

        with self.assertRaisesRegex(InstallIdentityChanged, "create_filesystems"):
            run_staged_contract(
                self.identity,
                confirmed=True,
                revalidate=revalidate,
                stage_runner=lambda stage, disk: stages.append(stage),
            )
        self.assertEqual(stages, ["partition_table", "create_filesystems"])
        self.assertEqual(checks, 3)

    def test_runner_failure_stops_pipeline(self):
        stages = []

        def runner(stage, disk):
            stages.append(stage)
            if stage == "mount_target":
                raise RuntimeError("simulated failure")

        with self.assertRaisesRegex(RuntimeError, "simulated failure"):
            run_staged_contract(
                self.identity,
                confirmed=True,
                revalidate=lambda: self.identity,
                stage_runner=runner,
            )
        self.assertEqual(stages, list(INSTALL_STAGES[:3]))

    def test_rejects_missing_callbacks(self):
        with self.assertRaisesRegex(TypeError, "callbacks"):
            run_staged_contract(
                self.identity,
                confirmed=True,
                revalidate=None,
                stage_runner=None,
            )


if __name__ == "__main__":
    unittest.main()
