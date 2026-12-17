import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

ROOT = Path(__file__).parent

for name in ("config", "transaction", "rollback"):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)

rollback_network = sys.modules["rollback"].rollback_network
NetworkTransaction = sys.modules["transaction"].NetworkTransaction


class RollbackTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.config = root / "etc/systemd/network/20-wired.network"
        self.state = root / "var/lib/smb-network-config"
        self.config.parent.mkdir(parents=True)
        self.original = b"[Match]\nName=ens18\n\n[Network]\nDHCP=yes\n"
        self.config.write_bytes(self.original)
        self.manager = NetworkTransaction(self.config, self.state)
        self.manager.begin({
            "interface": "ens18",
            "mode": "static",
            "address": "192.168.1.177/24",
            "gateway": "192.168.1.1",
            "dns": ["1.1.1.1"],
        })

    def tearDown(self):
        self.temp.cleanup()

    def test_restores_config_and_restarts_both_services(self):
        run = Mock(return_value=SimpleNamespace(returncode=0, stderr=""))
        self.assertEqual(rollback_network(self.manager, run), 0)
        self.assertEqual(self.config.read_bytes(), self.original)
        self.assertEqual(run.call_count, 2)
        self.assertEqual(
            [call.args[0][-1] for call in run.call_args_list],
            ["systemd-networkd.service", "systemd-resolved.service"],
        )

    def test_no_pending_transaction_does_not_restart_services(self):
        self.manager.rollback()
        run = Mock()
        self.assertEqual(rollback_network(self.manager, run), 0)
        run.assert_not_called()

    def test_restart_failure_returns_error(self):
        run = Mock(side_effect=[
            SimpleNamespace(returncode=1, stderr="networkd failed"),
        ])
        self.assertEqual(rollback_network(self.manager, run), 1)
        self.assertEqual(self.config.read_bytes(), self.original)
        run.assert_called_once()

    def test_retry_after_restart_failure_finishes_rollback(self):
        failed_run = Mock(return_value=SimpleNamespace(
            returncode=1, stderr="temporary networkd failure"
        ))

        self.assertEqual(rollback_network(self.manager, failed_run), 1)
        self.assertEqual(self.config.read_bytes(), self.original)
        self.assertTrue(self.manager.state_file.exists())

        successful_run = Mock(return_value=SimpleNamespace(
            returncode=0, stderr=""
        ))

        self.assertEqual(rollback_network(self.manager, successful_run), 0)
        self.assertEqual(successful_run.call_count, 2)
        self.assertEqual(self.config.read_bytes(), self.original)
        self.assertFalse(self.manager.state_file.exists())

    def test_command_exception_returns_error(self):
        run = Mock(side_effect=OSError("systemctl unavailable"))
        self.assertEqual(rollback_network(self.manager, run), 1)
        self.assertEqual(self.config.read_bytes(), self.original)


if __name__ == "__main__":
    unittest.main()
