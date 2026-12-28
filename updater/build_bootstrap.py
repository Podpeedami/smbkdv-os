#!/usr/bin/env python3
"""Build a signed standalone bootstrap package for legacy SMBKDV OTA helpers."""
import argparse
import hashlib
import json
import subprocess
import tarfile
import tempfile
from pathlib import Path

from updater.build_release import validate_signing_keys

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_FILES = {
    "bootstrap.py": ROOT / "updater/bootstrap.py",
    "updater/apply.py": ROOT / "updater/apply.py",
    "updater/daemon.py": ROOT / "updater/daemon.py",
    "updater/self_update_helper.py": ROOT / "updater/self_update_helper.py",
    "systemd/smbkdv-updater.service": ROOT / "systemd/smbkdv-updater.service",
}


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_bootstrap(version, private_key, public_key, output_dir):
    if not isinstance(version, str) or not version.replace(".", "").isdigit() or len(version.split(".")) != 3:
        raise ValueError("Version must use the exact X.Y.Z format")
    private_key, public_key = validate_signing_keys(private_key, public_key)
    if not all(path.is_file() for path in PACKAGE_FILES.values()):
        raise ValueError("One or more bootstrap source files are missing")

    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    archive_path = output / f"smbkdv-bootstrap-{version}.tar.gz"

    with tempfile.TemporaryDirectory(prefix="smbkdv-bootstrap-build-") as temp_name:
        temp = Path(temp_name)
        manifest = {
            "schema_version": 1,
            "purpose": "updater-bootstrap",
            "version": version,
            "files": {name: sha256(source) for name, source in sorted(PACKAGE_FILES.items())},
        }
        manifest_path = temp / "manifest.json"
        signature_path = temp / "manifest.sig"
        manifest_path.write_text(json.dumps(manifest, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        subprocess.run([
            "openssl", "pkeyutl", "-sign", "-inkey", str(private_key),
            "-rawin", "-in", str(manifest_path), "-out", str(signature_path),
        ], check=True)

        with tarfile.open(archive_path, "w:gz") as archive:
            for name, source in sorted(PACKAGE_FILES.items()):
                info = tarfile.TarInfo(name)
                info.size = source.stat().st_size
                info.mode = 0o755 if name in {"bootstrap.py", "updater/self_update_helper.py"} else 0o644
                with source.open("rb") as stream:
                    archive.addfile(info, stream)
            for name, source in (("manifest.json", manifest_path), ("manifest.sig", signature_path)):
                info = tarfile.TarInfo(name)
                info.size = source.stat().st_size
                info.mode = 0o644
                with source.open("rb") as stream:
                    archive.addfile(info, stream)

    print(f"Bootstrap package: {archive_path} ({archive_path.stat().st_size} bytes)")
    print(f"Manifest: {manifest_path}")
    print(f"Signature: {signature_path}")
    return archive_path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", required=True)
    parser.add_argument("--private-key", required=True, type=Path)
    parser.add_argument("--public-key", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    build_bootstrap(args.version, args.private_key, args.public_key, args.output_dir)


if __name__ == "__main__":
    main()
