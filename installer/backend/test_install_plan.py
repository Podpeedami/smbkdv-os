import unittest

from install_plan import InstallConfig, InstallPlanError, build_plan, validate_config


class InstallPlanTests(unittest.TestCase):
    def config(self, **changes):
        values = {
            "hostname": "smbkdv",
            "username": "admin",
            "timezone": "Europe/Berlin",
            "user_password_hash": "$6$rounds=5000$salt$" + "a" * 86,
            "boot_mode": "uefi",
        }
        values.update(changes)
        return InstallConfig(**values)

    def test_uefi_plan_contains_efi_and_root(self):
        plan = build_plan("/dev/sda", self.config())
        self.assertEqual(plan.boot_mode, "uefi")
        self.assertEqual(plan.partitions[0].mountpoint, "/boot/efi")
        self.assertEqual(plan.partitions[0].filesystem, "vfat")
        self.assertEqual(plan.partitions[1].mountpoint, "/")

    def test_bios_plan_contains_bios_grub_partition(self):
        plan = build_plan("/dev/vda", self.config(boot_mode="bios"))
        self.assertEqual(plan.partitions[0].type_code, "EF02")
        self.assertIsNone(plan.partitions[0].mountpoint)

    def test_rejects_invalid_hostname(self):
        with self.assertRaisesRegex(InstallPlanError, "hostname"):
            build_plan("/dev/sda", self.config(hostname="-bad"))

    def test_rejects_invalid_timezone_traversal(self):
        with self.assertRaisesRegex(InstallPlanError, "timezone"):
            validate_config(self.config(timezone="../etc"))

    def test_accepts_four_character_password(self):
        from install_plan import validate_password
        validate_password("abcd", "abcd")

    def test_rejects_password_shorter_than_four_characters(self):
        from install_plan import validate_password
        with self.assertRaisesRegex(InstallPlanError, "at least 4"):
            validate_password("abc", "abc")

    def test_rejects_password_confirmation_mismatch(self):
        from install_plan import validate_password
        with self.assertRaisesRegex(InstallPlanError, "do not match"):
            validate_password("abcd", "abce")

    def test_rejects_plaintext_password(self):
        with self.assertRaisesRegex(InstallPlanError, "crypt hash"):
            validate_config(self.config(user_password_hash="plaintext"))

    def test_requires_password_hash(self):
        with self.assertRaisesRegex(InstallPlanError, "crypt hash"):
            validate_config(self.config(user_password_hash=""))

    def test_rejects_partition_path_as_target(self):
        with self.assertRaisesRegex(InstallPlanError, "whole-disk"):
            build_plan("/dev/sda1", self.config())

    def test_rejects_non_block_device_path(self):
        with self.assertRaisesRegex(InstallPlanError, "whole-disk"):
            build_plan("/dev/../etc/passwd", self.config())

    def test_plan_is_pure_and_does_not_run_disk_commands(self):
        plan = build_plan("/dev/sda", self.config())
        self.assertEqual(plan.disk_path, "/dev/sda")
        self.assertIn("linux-image-amd64", plan.packages)
        self.assertIn("firmware-amd-graphics", plan.packages)
        self.assertIn("firmware-realtek", plan.packages)
        self.assertIn("wireless-regdb", plan.packages)
        self.assertNotIn("docker", plan.services)
        self.assertFalse(any("docker" in package for package in plan.packages))


    def test_accepts_valid_static_network(self):
        config = self.config(
            network_mode="static",
            network_address="192.168.1.177/24",
            network_gateway="192.168.1.1",
            network_dns="1.1.1.1, 8.8.8.8",
        )
        validate_config(config)

    def test_rejects_static_gateway_outside_subnet(self):
        config = self.config(
            network_mode="static",
            network_address="192.168.1.177/24",
            network_gateway="192.168.2.1",
            network_dns="1.1.1.1",
        )
        with self.assertRaisesRegex(InstallPlanError, "static network"):
            validate_config(config)

    def test_rejects_invalid_static_dns(self):
        config = self.config(
            network_mode="static",
            network_address="192.168.1.177/24",
            network_gateway="192.168.1.1",
            network_dns="not-an-ip",
        )
        with self.assertRaisesRegex(InstallPlanError, "static network"):
            validate_config(config)

    def test_accepts_dhcp_without_physical_interface(self):
        validate_config(self.config(network_interface="", network_mode="dhcp"))

    def test_rejects_static_network_without_interface(self):
        config = self.config(
            network_interface="",
            network_mode="static",
            network_address="192.168.1.177/24",
            network_gateway="192.168.1.1",
            network_dns="1.1.1.1",
        )
        with self.assertRaisesRegex(InstallPlanError, "requires a selected"):
            validate_config(config)

    def test_rejects_unsafe_interface_names(self):
        for name in ("eth*", "eth0 extra", "../eth0", "eth0\\nX", "a" * 16):
            with self.subTest(name=name):
                with self.assertRaisesRegex(InstallPlanError, "interface name"):
                    validate_config(self.config(network_interface=name))

    def test_rejects_unknown_network_mode(self):
        with self.assertRaisesRegex(InstallPlanError, "network mode"):
            validate_config(self.config(network_mode="manual"))


if __name__ == "__main__":
    unittest.main()
