#!/usr/bin/env python3
"""Build a signed SMBKDV OTA release package."""

import argparse
import hashlib
import json
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "installer" / "backend"))

from native_provision import _resolve_frontend_assets


VERSION_RE = re.compile(r"\A[0-9]+\.[0-9]+\.[0-9]+\Z")


def _run_openssl(args):
    try:
        return subprocess.run(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("Unable to execute OpenSSL key validation") from exc


def _regular_key_file(path, description, private=False):
    path = Path(path)

    try:
        info = path.lstat()
    except OSError as exc:
        raise ValueError(f"{description} does not exist") from exc

    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise ValueError(f"{description} must be a regular non-symlink file")

    if private and stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError(
            "Signing private key permissions must not allow group or other access"
        )

    return path


def validate_signing_keys(private_key, public_key):
    """Validate Ed25519 keys and prove that they form a matching pair."""
    private_key = _regular_key_file(
        private_key, "Signing private key", private=True
    )
    public_key = _regular_key_file(public_key, "Trusted public key")

    private_info = _run_openssl([
        "openssl", "pkey", "-in", str(private_key), "-text", "-noout",
    ])
    if (
        private_info.returncode != 0
        or b"ED25519 Private-Key:" not in private_info.stdout
    ):
        raise ValueError("Signing key must be a valid Ed25519 private key")

    public_info = _run_openssl([
        "openssl", "pkey", "-pubin", "-in", str(public_key),
        "-text_pub", "-noout",
    ])
    if (
        public_info.returncode != 0
        or b"ED25519 Public-Key:" not in public_info.stdout
    ):
        raise ValueError("Trusted key must be a valid Ed25519 public key")

    derived = _run_openssl([
        "openssl", "pkey", "-in", str(private_key),
        "-pubout", "-outform", "DER",
    ])
    supplied = _run_openssl([
        "openssl", "pkey", "-pubin", "-in", str(public_key),
        "-outform", "DER",
    ])

    if derived.returncode != 0 or supplied.returncode != 0:
        raise ValueError("Unable to derive or read Ed25519 public key")

    if derived.stdout != supplied.stdout:
        raise ValueError(
            "Signing private key does not match the trusted OTA public key"
        )

    return private_key, public_key


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def add_file(archive, source, name):
    info = tarfile.TarInfo(name)
    info.size = source.stat().st_size
    info.mode = 0o755 if source.stat().st_mode & 0o111 else 0o644
    with source.open("rb") as stream:
        archive.addfile(info, stream)


def disk_agent_payload_entries():
    """Disk-agent files shipped together so code and sandbox policy stay in sync."""
    return (
        (
            ROOT / "vendor/smb-manager/disk-agent/agent.py",
            "disk-agent/agent.py",
        ),
        (
            ROOT / "vendor/smb-manager/disk-agent/smb-disk-agent.service",
            "disk-agent/smb-disk-agent.service",
        ),
    )


def updater_payload_entries():
    """Files shipped in the updater component, including its systemd unit."""
    names = ("__init__.py", "updater.py", "apply.py", "daemon.py", "self_update_helper.py")
    entries = tuple(
        (ROOT / "updater" / name, f"updater/{name}")
        for name in names
    )
    return entries + (
        (
            ROOT / "systemd/smbkdv-updater-self-update.service",
            "updater/smbkdv-updater-self-update.service",
        ),
        (
            ROOT / "systemd/smbkdv-updater.service",
            "updater/smbkdv-updater.service",
        ),
    )


def build_release(version, private_key, public_key, output_dir):
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        raise ValueError("Version must use the exact X.Y.Z format")

    private_key, public_key = validate_signing_keys(
        private_key, public_key
    )

    output = Path(output_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)

    archive_path = output / "smbkdv-update.tar.gz"
    manifest_path = output / "manifest.json"
    signature_path = output / "manifest.sig"

    with tempfile.TemporaryDirectory(prefix="smbkdv-ota-build-") as temp_name:
        temp = Path(temp_name)
        frontend_archive = temp / "frontend.tar.gz"
        dashboard = temp / "dashboard"
        frontend_dist = temp / "frontend-dist"

        print("==> Building patched SMB Manager frontend", flush=True)
        subprocess.run(
            [
                sys.executable,
                str(ROOT / "installer" / "build-smb-frontend.py"),
                "--output",
                str(frontend_archive),
            ],
            cwd=ROOT,
            check=True,
        )

        print("==> Preparing Dashboard assets", flush=True)
        shutil.copytree(ROOT / "web", dashboard)
        with tarfile.open(frontend_archive, "r:gz") as archive:
            archive.extractall(frontend_dist, filter="data")

        _resolve_frontend_assets(frontend_dist, dashboard)

        required = [
            dashboard / "server.py",
            dashboard / "index.html",
            ROOT / "vendor/smb-manager/backend/app/main.py",
            ROOT / "vendor/smb-manager/disk-agent/agent.py",
            ROOT / "vendor/smb-manager/disk-agent/smb-disk-agent.service",
            ROOT / "network-agent/agent.py",
            ROOT / "network-config-agent/agent.py",
            ROOT / "systemd/smbkdv-updater-self-update.service",
            ROOT / "systemd/smbkdv-updater.service",
            ROOT / "network-config-agent/config.py",
            ROOT / "network-config-agent/transaction.py",
            ROOT / "network-config-agent/rollback.py",
            ROOT / "updater/__init__.py",
            ROOT / "updater/updater.py",
            ROOT / "updater/apply.py",
            ROOT / "updater/daemon.py",
            ROOT / "updater/self_update_helper.py",
        ]
        if not all(path.is_file() for path in required):
            raise ValueError("One or more required OTA source files are missing")

        assets = dashboard / "smb-manager-ui" / "assets"
        if not assets.is_dir() or not any(assets.iterdir()):
            raise ValueError("Resolved Dashboard frontend assets are missing")

        print("==> Creating OTA archive", flush=True)
        with tarfile.open(archive_path, "w:gz") as archive:
            add_file(archive, dashboard / "server.py", "dashboard/server.py")
            add_file(archive, dashboard / "index.html", "dashboard/index.html")
            add_file(
                archive,
                ROOT / "vendor/smb-manager/backend/app/main.py",
                "smb-manager/backend/app/main.py",
            )

            for source in sorted(assets.iterdir()):
                if source.is_file() and not source.is_symlink():
                    add_file(
                        archive,
                        source,
                        f"dashboard/smb-manager-ui/assets/{source.name}",
                    )

            for source, archive_name in disk_agent_payload_entries():
                add_file(archive, source, archive_name)
            add_file(
                archive,
                ROOT / "network-agent/agent.py",
                "network-agent/agent.py",
            )

            for source, archive_name in updater_payload_entries():
                add_file(archive, source, archive_name)

            for name in ("agent.py", "config.py", "transaction.py", "rollback.py"):
                add_file(
                    archive,
                    ROOT / "network-config-agent" / name,
                    f"network-config-agent/{name}",
                )

    manifest = {
        "schema_version": 1,
        "version": version,
        "archive": {
            "file": archive_path.name,
            "sha256": sha256(archive_path),
        },
        "components": [
            "dashboard",
            "smb-manager",
            "disk-agent",
            "network-agent",
            "network-config-agent",
            "updater",
        ],
    }

    manifest_path.write_text(
        json.dumps(manifest, sort_keys=True, indent=2) + "\n",
        encoding="utf-8",
    )

    print("==> Signing manifest", flush=True)
    subprocess.run(
        [
            "openssl", "pkeyutl", "-sign",
            "-inkey", str(private_key),
            "-rawin",
            "-in", str(manifest_path),
            "-out", str(signature_path),
        ],
        check=True,
    )

    print("==> Release package created")
    print(f"Version:   {version}")
    print(f"Archive:   {archive_path} ({archive_path.stat().st_size} bytes)")
    print(f"Manifest:  {manifest_path}")
    print(f"Signature: {signature_path}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", required=True)
    parser.add_argument("--private-key", required=True, type=Path)
    parser.add_argument("--public-key", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()

    try:
        build_release(
            args.version,
            args.private_key,
            args.public_key,
            args.output_dir,
        )
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    main()
