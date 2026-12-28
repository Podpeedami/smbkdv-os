import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

from updater.build_bootstrap import PACKAGE_FILES, build_bootstrap


class BootstrapBuildTests(unittest.TestCase):
    def test_package_contains_exact_signed_bootstrap_payload(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            private = root / "private.pem"
            public = root / "public.pem"
            output = root / "out"
            subprocess.run(["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(private)], check=True, capture_output=True)
            os.chmod(private, 0o600)
            subprocess.run(["openssl", "pkey", "-in", str(private), "-pubout", "-out", str(public)], check=True, capture_output=True)
            original = PACKAGE_FILES.copy()
            try:
                sources = {}
                for name in original:
                    source = root / name
                    source.parent.mkdir(parents=True, exist_ok=True)
                    source.write_text("test:" + name, encoding="utf-8")
                    sources[name] = source
                import updater.build_bootstrap as builder
                builder.PACKAGE_FILES = sources
                package = build_bootstrap("0.1.23", private, public, output)
                with tarfile.open(package, "r:gz") as archive:
                    names = set(archive.getnames())
                    self.assertEqual(names, set(sources) | {"manifest.json", "manifest.sig"})
                    manifest = __import__("json").load(archive.extractfile("manifest.json"))
                    self.assertEqual(manifest["purpose"], "updater-bootstrap")
                    self.assertEqual(set(manifest["files"]), set(sources))
            finally:
                import updater.build_bootstrap as builder
                builder.PACKAGE_FILES = original


if __name__ == "__main__":
    unittest.main()
