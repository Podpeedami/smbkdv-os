#!/usr/bin/env python3
"""Secure primitives for SMBKDV OS signed OTA releases."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import stat
import tarfile
import tempfile

from pathlib import Path, PurePosixPath


MAX_MANIFEST_SIZE = 64 * 1024
MAX_ARCHIVE_SIZE = 2 * 1024 * 1024 * 1024
MAX_EXTRACTED_SIZE = 4 * 1024 * 1024 * 1024
MAX_ARCHIVE_FILES = 5000
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class UpdateError(Exception):
    """Raised when an update cannot be safely verified or staged."""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_signature(
    manifest_path: Path,
    signature_path: Path,
    public_key_path: Path,
) -> None:
    """Verify the exact manifest bytes using an Ed25519 public key."""
    manifest_path = Path(manifest_path)
    signature_path = Path(signature_path)
    public_key_path = Path(public_key_path)

    if not manifest_path.is_file() or not signature_path.is_file():
        raise UpdateError("Manifest or signature file is missing")
    try:
        public_key_mode = public_key_path.lstat().st_mode
    except OSError as exc:
        raise UpdateError("Trusted public key is missing") from exc

    if not stat.S_ISREG(public_key_mode):
        raise UpdateError("Trusted public key must be a regular non-symlink file")

    if manifest_path.stat().st_size > MAX_MANIFEST_SIZE:
        raise UpdateError("Manifest is too large")

    result = subprocess.run(
        [
            "openssl", "pkeyutl", "-verify", "-pubin",
            "-inkey", str(public_key_path), "-rawin",
            "-in", str(manifest_path),
            "-sigfile", str(signature_path),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=15,
        check=False,
    )
    if result.returncode != 0:
        raise UpdateError("Manifest signature verification failed")


def verify_manifest(
    manifest_path: Path,
    signature_path: Path,
    public_key_path: Path,
) -> dict:
    """Verify signature first, then validate the manifest structure."""
    manifest_path = Path(manifest_path)
    verify_signature(manifest_path, signature_path, public_key_path)

    try:
        raw = manifest_path.read_bytes()
        manifest = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UpdateError("Manifest is not valid UTF-8 JSON") from exc

    if not isinstance(manifest, dict):
        raise UpdateError("Manifest root must be an object")
    if manifest.get("schema_version") != 1:
        raise UpdateError("Unsupported manifest schema")

    version = manifest.get("version")
    if not isinstance(version, str) or not version.strip() or len(version) > 64:
        raise UpdateError("Invalid release version")

    archive = manifest.get("archive")
    if not isinstance(archive, dict):
        raise UpdateError("Manifest archive entry is missing")

    filename = archive.get("file")
    digest = archive.get("sha256")
    if (
        not isinstance(filename, str)
        or not filename
        or Path(filename).name != filename
        or filename in {".", ".."}
    ):
        raise UpdateError("Invalid archive filename")
    if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
        raise UpdateError("Invalid archive SHA256")

    return manifest


def verify_archive(archive_path: Path, manifest: dict) -> None:
    """Check archive size and SHA256 against the signed manifest."""
    archive_path = Path(archive_path)

    if not archive_path.is_file():
        raise UpdateError("Update archive is missing")
    if archive_path.stat().st_size > MAX_ARCHIVE_SIZE:
        raise UpdateError("Update archive is too large")

    expected = manifest["archive"]["sha256"]
    actual = _sha256_file(archive_path)
    if actual != expected:
        raise UpdateError("Update archive SHA256 mismatch")


def safe_extract_archive(archive_path: Path, destination: Path) -> None:
    """Extract regular files and directories only; reject links and traversal."""
    archive_path = Path(archive_path)
    destination = Path(destination)

    if destination.is_symlink():
        raise UpdateError("Staging directory must not be a symlink")
    if destination.exists() and not destination.is_dir():
        raise UpdateError("Staging path must be a directory")
    if destination.exists() and any(destination.iterdir()):
        raise UpdateError("Staging directory must be empty")

    destination.mkdir(parents=True, exist_ok=True)
    destination = destination.resolve()

    seen: set[str] = set()
    path_types: dict[str, str] = {}
    total_size = 0

    try:
        with tarfile.open(archive_path, mode="r:*") as archive:
            members = archive.getmembers()
            if len(members) > MAX_ARCHIVE_FILES:
                raise UpdateError("Archive contains too many entries")

            for member in members:
                name = member.name
                if (
                    not isinstance(name, str)
                    or not name
                    or "\x00" in name
                    or "\\" in name
                ):
                    raise UpdateError("Archive contains an invalid path")

                # Validate raw components before PurePosixPath normalizes them.
                raw_parts = name.split("/")
                if member.isdir() and raw_parts[-1] == "":
                    raw_parts.pop()

                if (
                    name.startswith("/")
                    or not raw_parts
                    or any(part in {"", ".", ".."} for part in raw_parts)
                ):
                    raise UpdateError("Archive path traversal detected")

                relative = PurePosixPath(*raw_parts)
                normalized = relative.as_posix()

                if not normalized or normalized in seen:
                    raise UpdateError("Archive contains duplicate paths")

                entry_type = "directory" if member.isdir() else "file"

                parts = normalized.split("/")
                for index in range(1, len(parts)):
                    ancestor = "/".join(parts[:index])
                    if path_types.get(ancestor) == "file":
                        raise UpdateError(
                            "Archive file conflicts with a parent directory"
                        )

                if entry_type == "file":
                    prefix = normalized + "/"
                    if any(existing.startswith(prefix) for existing in path_types):
                        raise UpdateError(
                            "Archive file conflicts with existing child paths"
                        )

                path_types[normalized] = entry_type
                seen.add(normalized)

                if not (member.isdir() or member.isfile()):
                    raise UpdateError("Archive contains a link or special file")
                if member.size < 0:
                    raise UpdateError("Archive contains an invalid file size")

                total_size += member.size
                if total_size > MAX_EXTRACTED_SIZE:
                    raise UpdateError("Unpacked update exceeds size limit")

                target = destination.joinpath(*raw_parts)
                target_parent = target.parent.resolve()
                if not target_parent.is_relative_to(destination):
                    raise UpdateError("Archive path escapes staging directory")

                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    target.chmod(0o755)
                    continue

                target.parent.mkdir(parents=True, exist_ok=True)
                source = archive.extractfile(member)
                if source is None:
                    raise UpdateError("Cannot read archive file")

                with source, target.open("xb") as output:
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        output.write(chunk)

                target.chmod(0o755 if member.mode & 0o111 else 0o644)

    except (tarfile.TarError, OSError) as exc:
        raise UpdateError(f"Cannot safely extract update archive: {exc}") from exc


def stage_release(
    manifest_path: Path,
    signature_path: Path,
    public_key_path: Path,
    archive_path: Path,
    staging_directory: Path,
) -> dict:
    """Verify a signed release and unpack it into an empty staging directory."""
    manifest = verify_manifest(manifest_path, signature_path, public_key_path)

    if Path(archive_path).name != manifest["archive"]["file"]:
        raise UpdateError("Archive filename does not match signed manifest")

    verify_archive(archive_path, manifest)
    safe_extract_archive(archive_path, staging_directory)
    return manifest
