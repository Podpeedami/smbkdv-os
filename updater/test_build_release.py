import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from updater.build_release import (
    validate_signing_keys, VERSION_RE, disk_agent_payload_entries,
    updater_payload_entries,
)



class BuildReleasePayloadTests(unittest.TestCase):
    def test_disk_agent_payload_includes_agent_and_matching_systemd_unit(self):
        entries = disk_agent_payload_entries()
        archive_names = [archive_name for _, archive_name in entries]
        root = Path(__file__).resolve().parents[1]

        self.assertEqual(
            archive_names,
            ["disk-agent/agent.py", "disk-agent/smb-disk-agent.service"],
        )
        self.assertEqual(entries[0][0], root / "vendor/smb-manager/disk-agent/agent.py")
        self.assertEqual(
            entries[1][0],
            root / "vendor/smb-manager/disk-agent/smb-disk-agent.service",
        )
        self.assertTrue(all(source.is_file() for source, _ in entries))


    def test_updater_payload_includes_self_update_systemd_unit(self):
        entries = dict(
            (archive_name, source)
            for source, archive_name in updater_payload_entries()
        )
        archive_name = "updater/smbkdv-updater-self-update.service"
        self.assertIn(archive_name, entries)
        self.assertEqual(
            entries[archive_name],
            Path(__file__).resolve().parents[1]
            / "systemd/smbkdv-updater-self-update.service",
        )
        self.assertTrue(entries[archive_name].is_file())

    def test_updater_payload_includes_main_updater_systemd_unit(self):
        entries = dict(
            (archive_name, source)
            for source, archive_name in updater_payload_entries()
        )
        archive_name = "updater/smbkdv-updater.service"
        self.assertIn(archive_name, entries)
        self.assertEqual(
            entries[archive_name],
            Path(__file__).resolve().parents[1]
            / "systemd/smbkdv-updater.service",
        )
        self.assertTrue(entries[archive_name].is_file())


class BuildReleaseKeyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.private = self.root / "private.pem"
        self.public = self.root / "public.pem"
        self.other_private = self.root / "other-private.pem"
        self.other_public = self.root / "other-public.pem"

        self._generate_pair(self.private, self.public)
        self._generate_pair(self.other_private, self.other_public)

    def tearDown(self):
        self.temp.cleanup()

    def _generate_pair(self, private, public):
        subprocess.run(
            [
                "openssl", "genpkey", "-algorithm", "ED25519",
                "-out", str(private),
            ],
            check=True,
            capture_output=True,
        )
        os.chmod(private, 0o600)
        subprocess.run(
            [
                "openssl", "pkey", "-in", str(private),
                "-pubout", "-out", str(public),
            ],
            check=True,
            capture_output=True,
        )
        os.chmod(public, 0o644)

    def test_accepts_matching_ed25519_pair(self):
        result = validate_signing_keys(self.private, self.public)
        self.assertEqual(result, (self.private, self.public))

    def test_rejects_mismatched_pair(self):
        with self.assertRaisesRegex(ValueError, "does not match"):
            validate_signing_keys(self.private, self.other_public)

    def test_rejects_non_ed25519_private_key(self):
        rsa = self.root / "rsa.pem"
        subprocess.run(
            ["openssl", "genpkey", "-algorithm", "RSA", "-out", str(rsa),
             "-pkeyopt", "rsa_keygen_bits:2048"],
            check=True,
            capture_output=True,
        )
        os.chmod(rsa, 0o600)
        with self.assertRaisesRegex(ValueError, "Ed25519"):
            validate_signing_keys(rsa, self.public)

    def test_rejects_private_key_with_unsafe_permissions(self):
        os.chmod(self.private, 0o644)
        with self.assertRaisesRegex(ValueError, "permissions"):
            validate_signing_keys(self.private, self.public)

    def test_rejects_private_key_symlink(self):
        link = self.root / "private-link.pem"
        link.symlink_to(self.private)
        with self.assertRaisesRegex(ValueError, "non-symlink"):
            validate_signing_keys(link, self.public)

    def test_rejects_public_key_symlink(self):
        link = self.root / "public-link.pem"
        link.symlink_to(self.public)
        with self.assertRaisesRegex(ValueError, "non-symlink"):
            validate_signing_keys(self.private, link)

    def test_version_format_matches_updater_release_tags(self):
        for version in ("1.0.0", "12.34.56"):
            self.assertRegex(version, VERSION_RE)

        for version in ("v1.0.0", "1.0", "1.0.0-beta", "../1.0.0"):
            self.assertNotRegex(version, VERSION_RE)


if __name__ == "__main__":
    unittest.main()
