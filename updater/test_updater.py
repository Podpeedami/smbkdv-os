import hashlib
import io
import json
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

from updater.updater import UpdateError, stage_release, verify_manifest, safe_extract_archive


class UpdaterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.private = self.base / "private.pem"
        self.public = self.base / "public.pem"
        subprocess.run(
            ["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(self.private)],
            check=True, capture_output=True,
        )
        subprocess.run(
            ["openssl", "pkey", "-in", str(self.private), "-pubout", "-out", str(self.public)],
            check=True, capture_output=True,
        )
        self.manifest = self.base / "manifest.json"
        self.signature = self.base / "manifest.sig"
        self.archive = self.base / "smbkdv-update.tar.gz"
        self._make_archive()
        self._write_manifest()
        self._sign()

    def tearDown(self):
        self.temp.cleanup()

    def _make_archive(self):
        with tarfile.open(self.archive, "w:gz") as tar:
            data = b"safe dashboard update\n"
            info = tarfile.TarInfo("dashboard/server.py")
            info.size = len(data)
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(data))

    def _write_manifest(self, digest=None):
        if digest is None:
            digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        payload = {
            "schema_version": 1,
            "version": "1.0.0",
            "archive": {
                "file": self.archive.name,
                "sha256": digest,
            },
        }
        self.manifest.write_text(
            json.dumps(payload, sort_keys=True, separators=(",", ":")),
            encoding="utf-8",
        )

    def _sign(self):
        subprocess.run(
            [
                "openssl", "pkeyutl", "-sign", "-inkey", str(self.private),
                "-rawin", "-in", str(self.manifest), "-out", str(self.signature),
            ],
            check=True, capture_output=True,
        )

    def test_valid_release_is_verified_and_staged(self):
        destination = self.base / "staging"
        result = stage_release(
            self.manifest, self.signature, self.public, self.archive, destination
        )
        self.assertEqual(result["version"], "1.0.0")
        self.assertEqual(
            (destination / "dashboard/server.py").read_bytes(),
            b"safe dashboard update\n",
        )

    def test_tampered_manifest_is_rejected(self):
        self.manifest.write_text('{"schema_version":1,"version":"9.9.9"}')
        with self.assertRaises(UpdateError):
            verify_manifest(self.manifest, self.signature, self.public)

    def test_symlink_trusted_public_key_is_rejected(self):
        key_link = self.base / "trusted-key-link.pem"
        key_link.symlink_to(self.public)

        with self.assertRaisesRegex(UpdateError, "regular non-symlink"):
            verify_manifest(self.manifest, self.signature, key_link)

    def test_archive_hash_mismatch_is_rejected(self):
        self.archive.write_bytes(self.archive.read_bytes() + b"tampered")
        with self.assertRaises(UpdateError):
            stage_release(
                self.manifest, self.signature, self.public,
                self.archive, self.base / "staging",
            )

    def test_archive_path_traversal_is_rejected(self):
        malicious = self.base / "traversal.tar"
        with tarfile.open(malicious, "w") as tar:
            data = b"outside"
            info = tarfile.TarInfo("../outside.txt")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        with self.assertRaises(UpdateError):
            safe_extract_archive(malicious, self.base / "staging")

    def test_archive_rejects_normalized_traversal_paths(self):
        malicious_names = [
            "dashboard/./evil.txt",
            "dashboard//evil.txt",
            "dashboard/../evil.txt",
            "/tmp/evil.txt",
        ]

        for index, name in enumerate(malicious_names):
            with self.subTest(name=name):
                malicious = self.base / f"malicious-{index}.tar"
                destination = self.base / f"staging-{index}"

                with tarfile.open(malicious, "w") as tar:
                    data = b"outside"
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))

                with self.assertRaises(UpdateError):
                    safe_extract_archive(malicious, destination)

                self.assertFalse(self.base.joinpath("outside.txt").exists())
                self.assertFalse(self.base.joinpath("tmp/evil.txt").exists())

    def test_archive_accepts_directory_with_trailing_slash(self):
        archive_path = self.base / "directory.tar"
        destination = self.base / "directory-staging"

        with tarfile.open(archive_path, "w") as tar:
            info = tarfile.TarInfo("dashboard/")
            info.type = tarfile.DIRTYPE
            tar.addfile(info)

            data = b"safe"
            file_info = tarfile.TarInfo("dashboard/safe.txt")
            file_info.size = len(data)
            tar.addfile(file_info, io.BytesIO(data))

        safe_extract_archive(archive_path, destination)
        self.assertEqual(
            (destination / "dashboard/safe.txt").read_bytes(),
            b"safe",
        )

    def test_archive_symlink_is_rejected(self):
        malicious = self.base / "symlink.tar"
        with tarfile.open(malicious, "w") as tar:
            info = tarfile.TarInfo("dashboard/link")
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            tar.addfile(info)
        with self.assertRaises(UpdateError):
            safe_extract_archive(malicious, self.base / "staging")

    def test_nonempty_staging_directory_is_rejected(self):
        destination = self.base / "staging"
        destination.mkdir()
        (destination / "keep.txt").write_text("keep")
        with self.assertRaises(UpdateError):
            safe_extract_archive(self.archive, destination)
        self.assertEqual((destination / "keep.txt").read_text(), "keep")

    def test_symlink_staging_directory_is_rejected(self):
        real = self.base / "real"
        real.mkdir()
        link = self.base / "staging-link"
        link.symlink_to(real, target_is_directory=True)
        with self.assertRaises(UpdateError):
            safe_extract_archive(self.archive, link)
        self.assertEqual(list(real.iterdir()), [])


    def test_archive_rejects_backslash_paths(self):
        malicious = self.base / "backslash.tar"
        name = "dashboard" + chr(92) + "evil.txt"

        with tarfile.open(malicious, "w") as tar:
            data = b"unsafe"
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))

        with self.assertRaises(UpdateError):
            safe_extract_archive(malicious, self.base / "backslash-staging")


    def test_archive_rejects_file_as_parent_directory(self):
        for index, names in enumerate([
            ["dashboard", "dashboard/server.py"],
            ["dashboard/server.py", "dashboard"],
        ]):
            with self.subTest(order=names):
                archive_path = self.base / f"conflict-{index}.tar"
                destination = self.base / f"conflict-staging-{index}"

                with tarfile.open(archive_path, "w") as tar:
                    for name in names:
                        data = b"content"
                        info = tarfile.TarInfo(name)
                        info.size = len(data)
                        tar.addfile(info, io.BytesIO(data))

                with self.assertRaises(UpdateError):
                    safe_extract_archive(archive_path, destination)


if __name__ == "__main__":
    unittest.main()
