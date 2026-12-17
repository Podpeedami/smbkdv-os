import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parent
for name in ("config", "transaction"):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    import sys
    sys.modules[name] = module
    spec.loader.exec_module(module)

NetworkTransaction = sys.modules["transaction"].NetworkTransaction


class NetworkTransactionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.config = root / "etc/network/20-wired.network"
        self.state = root / "var/lib/smb-network-config"
        self.manager = NetworkTransaction(self.config, self.state)
        self.config.parent.mkdir(parents=True)
        self.original = b"[Match]\nName=ens18\n\n[Network]\nDHCP=yes\n"
        self.config.write_bytes(self.original)
        self.new_config = {
            "interface": "ens18",
            "mode": "static",
            "address": "192.168.1.177/24",
            "gateway": "192.168.1.1",
            "dns": ["1.1.1.1"],
        }

    def tearDown(self):
        self.temp.cleanup()

    def test_begin_saves_backup_and_writes_new_config(self):
        transaction_id = self.manager.begin(self.new_config)
        self.assertEqual(len(transaction_id), 32)
        self.assertNotEqual(self.config.read_bytes(), self.original)
        self.assertTrue(self.manager.state_file.exists())

    def test_begin_accepts_preselected_transaction_id(self):
        transaction_id = "b" * 32
        result = self.manager.begin(
            self.new_config, transaction_id=transaction_id
        )
        self.assertEqual(result, transaction_id)
        self.assertEqual(self.manager._read_state()["id"], transaction_id)

    def test_begin_rejects_invalid_preselected_transaction_id(self):
        for transaction_id in ("wrong", "B" * 32, "../" + "a" * 29):
            with self.subTest(transaction_id=transaction_id):
                with self.assertRaises(ValueError):
                    self.manager.begin(
                        self.new_config, transaction_id=transaction_id
                    )
        self.assertFalse(self.manager.state_file.exists())

    def test_rollback_restores_original_file(self):
        self.manager.begin(self.new_config)
        self.assertTrue(self.manager.rollback())
        self.assertEqual(self.config.read_bytes(), self.original)
        self.assertFalse(self.manager.state_file.exists())

    def test_confirm_keeps_new_config(self):
        transaction_id = self.manager.begin(self.new_config)
        changed = self.config.read_bytes()
        self.assertTrue(self.manager.confirm(transaction_id))
        self.assertEqual(self.config.read_bytes(), changed)
        self.assertFalse(self.manager.state_file.exists())

    def test_wrong_transaction_id_cannot_confirm_or_rollback(self):
        self.manager.begin(self.new_config)
        with self.assertRaises(ValueError):
            self.manager.confirm("wrong")
        with self.assertRaises(ValueError):
            self.manager.rollback("wrong")
        self.assertTrue(self.manager.state_file.exists())

    def test_second_transaction_is_rejected(self):
        self.manager.begin(self.new_config)
        with self.assertRaises(RuntimeError):
            self.manager.begin({"interface": "ens18", "mode": "dhcp"})

    def test_rollback_removes_file_if_it_did_not_exist_before(self):
        self.config.unlink()
        self.manager.begin({"interface": "ens18", "mode": "dhcp"})
        self.assertTrue(self.config.exists())
        self.assertTrue(self.manager.rollback())
        self.assertFalse(self.config.exists())

    def test_no_pending_transaction_to_rollback(self):
        self.assertFalse(self.manager.rollback())


    def test_corrupted_backup_does_not_modify_network_config(self):
        import json

        self.manager.begin(self.new_config)
        changed = self.config.read_bytes()

        state = json.loads(self.manager.state_file.read_text())
        state["backup"] = "not-valid-base64!"
        self.manager.state_file.write_text(json.dumps(state))

        with self.assertRaises(RuntimeError):
            self.manager.rollback()

        self.assertEqual(self.config.read_bytes(), changed)
        self.assertTrue(self.manager.state_file.exists())

    def test_symlink_config_is_rejected_without_modifying_target(self):
        self.manager.begin(self.new_config)
        self.manager.rollback()

        target = self.config.parent / "outside.txt"
        target.write_text("do not modify")
        self.config.unlink()
        self.config.symlink_to(target)

        with self.assertRaises(RuntimeError):
            self.manager.begin(self.new_config)

        self.assertEqual(target.read_text(), "do not modify")
        self.assertTrue(self.config.is_symlink())

    def test_state_directory_permissions_are_restricted(self):
        self.manager.begin(self.new_config)
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o700)

    def test_state_symlink_is_rejected(self):
        self.manager.begin(self.new_config)
        self.manager.confirm(
            self.manager._read_state()["id"]
        )

        outside = self.state.parent / "outside-state.json"
        outside.write_text("{}")
        self.manager.state_file.symlink_to(outside)

        with self.assertRaises(OSError):
            self.manager.begin(self.new_config)

        self.assertEqual(outside.read_text(), "{}")


if __name__ == "__main__":
    unittest.main()
