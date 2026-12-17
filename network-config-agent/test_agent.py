import importlib.util
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).parent

for name in ("config", "transaction", "agent"):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)

agent = sys.modules["agent"]


class AgentOperationTests(unittest.TestCase):
    def setUp(self):
        self.manager = Mock()
        self.manager.begin.return_value = "a" * 32
        self.manager.rollback.return_value = True
        self.manager.confirm.return_value = True
        self.manager._read_state.return_value = {"id": "a" * 32}
        self.systemctl = Mock()
        self.networkctl = Mock()
        physical_check = patch.object(
            agent, "is_physical_ethernet", return_value=True
        )
        physical_check.start()
        self.addCleanup(physical_check.stop)

        self.config = {
            "interface": "ens18",
            "mode": "static",
            "address": "192.168.1.177/24",
            "gateway": "192.168.1.1",
            "dns": ["1.1.1.1"],
        }

    def test_apply_rejects_non_physical_interface_before_changes(self):
        with patch.object(agent, "is_physical_ethernet", return_value=False):
            with self.assertRaisesRegex(ValueError, "physical Ethernet"):
                agent.apply_config(
                    self.config, self.manager, self.systemctl, self.networkctl
                )
        self.manager.begin.assert_not_called()
        self.systemctl.assert_not_called()
        self.networkctl.assert_not_called()

    def test_apply_starts_rollback_timer(self):
        result = agent.apply_config(
            self.config, self.manager, self.systemctl, self.networkctl
        )
        self.assertEqual(result["transaction_id"], "a" * 32)
        self.assertEqual(result["status"], "pending")
        self.manager.begin.assert_called_once_with(self.config)
        self.systemctl.assert_called_once_with("restart")
        self.networkctl.assert_has_calls([
            unittest.mock.call("reload"),
            unittest.mock.call("reconfigure", "ens18"),
        ])

    def test_apply_uses_preselected_transaction_id(self):
        transaction_id = "b" * 32
        self.manager.begin.return_value = transaction_id
        payload = {**self.config, "transaction_id": transaction_id}

        result = agent.apply_config(
            payload, self.manager, self.systemctl, self.networkctl
        )

        self.assertEqual(result["transaction_id"], transaction_id)
        self.manager.begin.assert_called_once_with(
            self.config, transaction_id=transaction_id
        )

    def test_apply_rejects_invalid_preselected_transaction_id(self):
        payload = {**self.config, "transaction_id": "INVALID"}
        with self.assertRaises(ValueError):
            agent.apply_config(
                payload, self.manager, self.systemctl, self.networkctl
            )
        self.manager.begin.assert_not_called()
        self.systemctl.assert_not_called()

    def test_apply_timer_failure_does_not_write_configuration(self):
        self.systemctl.side_effect = RuntimeError("timer failed")
        with self.assertRaises(RuntimeError):
            agent.apply_config(
                self.config, self.manager, self.systemctl, self.networkctl
            )
        self.manager.begin.assert_not_called()
        self.networkctl.assert_not_called()

    def test_apply_failure_restores_previous_configuration(self):
        self.networkctl.side_effect = [
            RuntimeError("networkctl failed"),
            None,
            None,
        ]
        with self.assertRaises(RuntimeError):
            agent.apply_config(
                self.config, self.manager, self.systemctl, self.networkctl
            )

        self.manager.restore_pending.assert_called_once_with("a" * 32)
        self.manager.finish_rollback.assert_called_once_with("a" * 32)
        self.systemctl.assert_has_calls([
            unittest.mock.call("restart"),
            unittest.mock.call("restart", "systemd-networkd.service"),
            unittest.mock.call("restart", "systemd-resolved.service"),
            unittest.mock.call("stop"),
        ])
        self.assertEqual(self.networkctl.call_count, 2)

    def test_networkctl_rejects_unsafe_interface(self):
        runner = Mock()
        with self.assertRaises(ValueError):
            agent.networkctl("reconfigure", "ens18;reboot", run=runner)
        runner.assert_not_called()

    def test_confirm_checks_id_and_stops_timer(self):
        result = agent.confirm_config(
            {"transaction_id": "a" * 32},
            self.manager,
            self.systemctl,
        )
        self.assertEqual(result["status"], "confirmed")
        self.manager.confirm.assert_called_once_with("a" * 32)
        self.systemctl.assert_called_once_with("stop")

    def test_confirm_rejects_invalid_id(self):
        with self.assertRaises(ValueError):
            agent.confirm_config(
                {"transaction_id": "wrong"},
                self.manager,
                self.systemctl,
            )
        self.manager.confirm.assert_not_called()
        self.systemctl.assert_not_called()

    def test_rollback_restores_and_stops_timer(self):
        result = agent.rollback_config(
            self.manager, self.systemctl, self.networkctl
        )
        self.assertEqual(result["status"], "rolled_back")
        self.manager.restore_pending.assert_called_once_with("a" * 32)
        self.manager.finish_rollback.assert_called_once_with("a" * 32)
        self.networkctl.assert_called_once_with("reload")
        self.systemctl.assert_has_calls([
            unittest.mock.call("restart", "systemd-networkd.service"),
            unittest.mock.call("restart", "systemd-resolved.service"),
            unittest.mock.call("stop"),
        ])

    def test_rollback_without_pending_transaction_does_not_stop_timer(self):
        self.manager.rollback.return_value = False
        self.manager._read_state.return_value = None
        result = agent.rollback_config(
            self.manager, self.systemctl, self.networkctl
        )
        self.assertEqual(result["status"], "no_pending_transaction")
        self.systemctl.assert_not_called()
        self.networkctl.assert_not_called()

    def test_manual_rollback_keeps_pending_state_if_restart_fails(self):
        self.systemctl.side_effect = [
            None,
            RuntimeError("networkd restart failed"),
        ]
        with self.assertRaises(RuntimeError):
            agent.rollback_config(
                self.manager, self.systemctl, self.networkctl
            )
        self.manager.restore_pending.assert_called_once_with("a" * 32)
        self.manager.finish_rollback.assert_not_called()
        self.assertEqual(
            self.manager._read_state.return_value["id"], "a" * 32
        )


class AgentHttpTests(unittest.TestCase):
    def test_unknown_post_route_is_not_found(self):
        handler = object.__new__(agent.Handler)
        handler.path = "/v1/unknown"
        handler.send_json = Mock()
        agent.Handler.do_POST(handler)
        handler.send_json.assert_called_once_with(
            404, {"error": "not_found"}
        )

    def test_get_is_not_allowed(self):
        handler = object.__new__(agent.Handler)
        handler.send_json = Mock()
        agent.Handler.do_GET(handler)
        handler.send_json.assert_called_once_with(
            405, {"error": "method_not_allowed"}
        )


if __name__ == "__main__":
    unittest.main()
