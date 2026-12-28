import json
import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import updater.build_bootstrap as builder


class BootstrapBuildTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.private = self.root / "private.pem"
        self.public = self.root / "public.pem"
        subprocess.run(
            ["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(self.private)],
            check=True, capture_output=True,
        )
        os.chmod(self.private, 0o600)
        subprocess.run(
            ["openssl", "pkey", "-in", str(self.private), "-pubout", "-out", str(self.public)],
            check=True, capture_output=True,
        )

    def tearDown(self):
        self.temporary.cleanup()

    def test_package_contains_exact_payload_and_valid_signature(self):
        sources = {}
        for name in builder.PACKAGE_FILES:
            source = self.root / "sources" / name
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text("test:" + name, encoding="utf-8")
            sources[name] = source

        with patch.object(builder, "PACKAGE_FILES", sources):
            package = builder.build_bootstrap(
                "0.1.23", self.private, self.public, self.root / "out"
            )

        with tarfile.open(package, "r:gz") as archive:
            names = set(archive.getnames())
            self.assertEqual(
                names, set(sources) | {"manifest.json", "manifest.sig"}
            )
            manifest_raw = archive.extractfile("manifest.json").read()
            signature_raw = archive.extractfile("manifest.sig").read()
            manifest = json.loads(manifest_raw)
            self.assertEqual(manifest["purpose"], "updater-bootstrap")
            self.assertEqual(manifest["version"], "0.1.23")
            self.assertEqual(set(manifest["files"]), set(sources))
            for name, source in sources.items():
                self.assertEqual(
                    manifest["files"][name],
                    builder.sha256(source),
                )

        manifest_path = self.root / "manifest.json"
        signature_path = self.root / "manifest.sig"
        manifest_path.write_bytes(manifest_raw)
        signature_path.write_bytes(signature_raw)
        subprocess.run(
            [
                "openssl", "pkeyutl", "-verify", "-pubin",
                "-inkey", str(self.public), "-rawin",
                "-in", str(manifest_path), "-sigfile", str(signature_path),
            ],
            check=True, capture_output=True,
        )

    def test_rejects_non_semver_version(self):
        with self.assertRaisesRegex(ValueError, "X.Y.Z"):
            builder.build_bootstrap(
                "0.1.23.4", self.private, self.public, self.root / "out"
            )


if __name__ == "__main__":
    unittest.main()
