import unittest
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace

from disk_guard import DiskIdentity, DiskSafetyError
from debian_bootstrap import BootstrapError, TargetConfig, bootstrap_debian, validate_target_config, _host_resolver_config


class DebianBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.identity = DiskIdentity(
            path="/dev/sdb", size_bytes=20_000_000_000,
            model="QEMU HARDDISK", serial="SAFE-SERIAL-001",
            wwn="", major_minor="8:16",
        )
        self.config = TargetConfig(
            hostname="smbkdv", username="admin", timezone="Europe/Berlin",
            password_hash="$6$rounds=5000$salt$" + "a" * 86,
            locale="en_US.UTF-8", keyboard="us", boot_mode="uefi",
        )
        from unittest.mock import patch
        self.native_provision_patch = patch("debian_bootstrap.install_native_stack")
        self.native_provision_patch.start()
        self.addCleanup(self.native_provision_patch.stop)
        self.provisioning = tempfile.TemporaryDirectory()
        provisioning = Path(self.provisioning.name)
        (provisioning / "install-smbkdv.sh").write_text("#!/bin/sh\n")
        (provisioning / "smbkdv-firstboot.service").write_text("[Service]\n")
        dashboard = provisioning / "web"
        dashboard.mkdir()
        (dashboard / "server.py").write_text("# dashboard test fixture\\n")
        (dashboard / "index.html").write_text("<html></html>\\n")
        (provisioning / "smbkdv-dashboard.service").write_text("[Service]\\n")

    def tearDown(self):
        self.provisioning.cleanup()

    def test_copy_binary_dashboard_asset_without_utf8_decoding(self):
        from debian_bootstrap import _copy_file
        with tempfile.TemporaryDirectory() as source_dir, tempfile.TemporaryDirectory() as target_dir:
            source = Path(source_dir) / "asset.bin"
            source.write_bytes(bytes.fromhex("62696e6172792d6173736574f0a591"))
            _copy_file(Path(target_dir), source, "/opt/smbkdv-os/web/asset.bin")
            copied = Path(target_dir) / "opt/smbkdv-os/web/asset.bin"
            self.assertEqual(copied.read_bytes(), bytes.fromhex("62696e6172792d6173736574f0a591"))

    def test_resolver_config_replaces_non_utf8_comment_bytes(self):
        from unittest.mock import patch
        malformed = "# bad" + chr(0xa5) + "\nnameserver 1.1.1.1\n"
        with patch.object(Path, "read_text", return_value=malformed) as read_text:
            result = _host_resolver_config()
        self.assertEqual(result, "nameserver 1.1.1.1\n")
        self.assertEqual(read_text.call_args.kwargs["encoding"], "utf-8")
        self.assertEqual(read_text.call_args.kwargs["errors"], "replace")

    def test_rejects_invalid_configuration(self):
        with self.assertRaisesRegex(BootstrapError, "hostname"):
            validate_target_config(TargetConfig(
                hostname="../bad", username="admin", timezone="Europe/Berlin",
                password_hash=self.config.password_hash, locale="en_US.UTF-8",
                keyboard="us", boot_mode="uefi",
            ))

    def test_identity_change_stops_before_mount(self):
        calls = []
        def run(argv, **kwargs):
            calls.append(argv)
            return SimpleNamespace(stdout="", stderr="")
        with self.assertRaisesRegex(DiskSafetyError, "identity changed"):
            bootstrap_debian(
                self.identity, self.config,
                revalidate=lambda **_kwargs: DiskIdentity(
                    path="/dev/sdb", size_bytes=1, model="QEMU HARDDISK",
                    serial="SAFE-SERIAL-001", wwn="", major_minor="8:16"),
                run=run, mount_root="/tmp/smbkdv-bootstrap-test",
                provisioning_dir=self.provisioning.name,
            )
        self.assertEqual(calls, [])

    def test_mount_and_debootstrap_commands_use_only_selected_partitions(self):
        calls = []
        def run(argv, **kwargs):
            calls.append((argv, kwargs))
            if argv[0] == "blkid":
                return SimpleNamespace(stdout="test-uuid\n", stderr="")
            return SimpleNamespace(stdout="", stderr="")
        # Stop after the first chroot operation to avoid needing a real target.
        def fail_on_chroot(argv, **kwargs):
            result = run(argv, **kwargs)
            if argv[0] == "chroot":
                raise OSError("test stop")
            return result
        with self.assertRaises(BootstrapError):
            bootstrap_debian(
                self.identity, self.config,
                revalidate=lambda **_kwargs: self.identity,
                run=fail_on_chroot, mount_root="/tmp/smbkdv-bootstrap-test",
            )
        commands = [entry[0] for entry in calls]
        self.assertIn(["mount", "/dev/sdb2", "/tmp/smbkdv-bootstrap-test"], commands)
        self.assertIn(["mount", "/dev/sdb1", "/tmp/smbkdv-bootstrap-test/boot/efi"], commands)
        debootstrap = next(cmd for cmd in commands if cmd[0] == "debootstrap")
        self.assertEqual(debootstrap[-2:], ["/tmp/smbkdv-bootstrap-test", "https://deb.debian.org/debian"])
        self.assertNotIn("/dev/sda", str(commands))
        self.assertIn(["umount", "/tmp/smbkdv-bootstrap-test/boot/efi"], commands)
        self.assertIn(["umount", "/tmp/smbkdv-bootstrap-test"], commands)
        debootstrap_include = next(part.split("=", 1)[1].split(",")
                                   for part in debootstrap if part.startswith("--include="))
        self.assertIn("systemd", debootstrap_include)
        self.assertNotIn("systemd-networkd", debootstrap_include)


    def test_debootstrap_failure_includes_stdout_and_stderr(self):
        calls = []
        def run(argv, **kwargs):
            calls.append(argv)
            if argv[0] == "debootstrap":
                raise subprocess.CalledProcessError(
                    1, argv, output="retrieving Release\n",
                    stderr="Could not resolve deb.debian.org\n",
                )
            return SimpleNamespace(stdout="", stderr="")
        with self.assertRaisesRegex(BootstrapError, "Could not resolve deb.debian.org"):
            bootstrap_debian(
                self.identity, self.config,
                revalidate=lambda **_kwargs: self.identity,
                run=run, mount_root="/tmp/smbkdv-bootstrap-diagnostic",
                provisioning_dir=self.provisioning.name,
            )
        debootstrap = next(cmd for cmd in calls if cmd[0] == "debootstrap")
        self.assertIn("--verbose", debootstrap)
        self.assertIn("--keyring=/usr/share/keyrings/debian-archive-keyring.gpg", debootstrap)
        self.assertIn("--components=main,contrib,non-free-firmware", debootstrap)
        self.assertEqual(debootstrap[-1], "https://deb.debian.org/debian")

    def test_successful_uefi_setup_installs_removable_grub_and_enables_dhcp(self):
        calls = []
        def run(argv, **kwargs):
            calls.append((argv, kwargs))
            if argv[0] == "blkid":
                return SimpleNamespace(stdout="uuid-value\\n", stderr="")
            return SimpleNamespace(stdout="", stderr="")
        bootstrap_debian(
            self.identity, self.config, revalidate=lambda **_kwargs: self.identity,
            run=run, mount_root="/tmp/smbkdv-bootstrap-uefi-success",
            provisioning_dir=self.provisioning.name,
        )
        commands = [entry[0] for entry in calls]
        debootstrap = next(cmd for cmd in commands if cmd[0] == "debootstrap")
        debootstrap_include = next(part.split("=", 1)[1].split(",")
                                   for part in debootstrap if part.startswith("--include="))
        self.assertIn("systemd", debootstrap_include)
        self.assertNotIn("systemd-networkd", debootstrap_include)
        apt_install = next(cmd for cmd in commands if cmd[:5] == [
            "chroot", "/tmp/smbkdv-bootstrap-uefi-success", "apt-get", "install", "-y"])
        self.assertIn("systemd", apt_install)
        self.assertNotIn("systemd-networkd", apt_install)
        self.assertNotIn("grub-efi-amd64", debootstrap)
        self.assertNotIn("shim-signed", debootstrap)
        preseed = next(i for i, cmd in enumerate(commands)
                       if cmd[:3] == ["chroot", "/tmp/smbkdv-bootstrap-uefi-success", "debconf-set-selections"])
        install = next(i for i, cmd in enumerate(commands)
                       if cmd[:5] == ["chroot", "/tmp/smbkdv-bootstrap-uefi-success", "apt-get", "install", "-y"]
                       and "grub-efi-amd64" in cmd)
        grub_index = next(i for i, cmd in enumerate(commands)
                          if cmd[:3] == ["chroot", "/tmp/smbkdv-bootstrap-uefi-success", "grub-install"])
        self.assertLess(preseed, install)
        self.assertLess(install, grub_index)
        self.assertIn("grub-efi-amd64 grub-efi/install_devices_empty boolean true",
                      calls[preseed][1]["input"])
        grub = commands[grub_index]
        self.assertIn("--no-nvram", grub)
        self.assertIn("--removable", grub)
        self.assertIn(["chroot", "/tmp/smbkdv-bootstrap-uefi-success", "systemctl", "enable", "systemd-networkd"], commands)
        self.assertTrue(any("DEBIAN_FRONTEND" in str(kwargs.get("env")) for _, kwargs in calls))
        self.assertIn(["umount", "/tmp/smbkdv-bootstrap-uefi-success/dev/pts"], commands)


    def test_bios_preseeds_before_installing_grub_pc(self):
        config = TargetConfig(
            hostname="smbkdv", username="admin", timezone="Europe/Berlin",
            password_hash=self.config.password_hash, locale="en_US.UTF-8",
            keyboard="us", boot_mode="bios",
        )
        calls = []
        def run(argv, **kwargs):
            calls.append((argv, kwargs))
            if argv[0] == "blkid":
                return SimpleNamespace(stdout="root-uuid\\n", stderr="")
            return SimpleNamespace(stdout="", stderr="")
        bootstrap_debian(
            self.identity, config, revalidate=lambda **_kwargs: self.identity,
            run=run, mount_root="/tmp/smbkdv-bootstrap-bios-success",
            provisioning_dir=self.provisioning.name,
        )
        commands = [entry[0] for entry in calls]
        debootstrap = next(cmd for cmd in commands if cmd[0] == "debootstrap")
        self.assertNotIn("grub-pc", debootstrap)
        preseed = next(i for i, cmd in enumerate(commands)
                       if cmd[:3] == ["chroot", "/tmp/smbkdv-bootstrap-bios-success", "debconf-set-selections"])
        install = next(i for i, cmd in enumerate(commands)
                       if cmd[:5] == ["chroot", "/tmp/smbkdv-bootstrap-bios-success", "apt-get", "install", "-y"]
                       and "grub-pc" in cmd)
        grub = next(i for i, cmd in enumerate(commands)
                    if cmd[:3] == ["chroot", "/tmp/smbkdv-bootstrap-bios-success", "grub-install"])
        self.assertLess(preseed, install)
        self.assertLess(install, grub)
        self.assertIn("grub-pc grub-pc/install_devices multiselect /dev/sdb",
                      calls[preseed][1]["input"])
        self.assertIn("/dev/sdb", commands[grub][-1])

    def test_bios_does_not_mount_efi_partition(self):
        config = TargetConfig(
            hostname="smbkdv", username="admin", timezone="Europe/Berlin",
            password_hash=self.config.password_hash, locale="en_US.UTF-8",
            keyboard="us", boot_mode="bios",
        )
        calls = []
        def run(argv, **kwargs):
            calls.append(argv)
            if argv[0] == "chroot":
                raise OSError("test stop")
            return SimpleNamespace(stdout="", stderr="")
        with self.assertRaises(BootstrapError):
            bootstrap_debian(
                self.identity, config, revalidate=lambda **_kwargs: self.identity,
                run=run, mount_root="/tmp/smbkdv-bootstrap-bios-test",
                provisioning_dir=self.provisioning.name,
            )
        self.assertNotIn("/dev/sdb1", str(calls))


if __name__ == "__main__":
    unittest.main()
