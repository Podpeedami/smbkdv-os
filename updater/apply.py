#!/usr/bin/env python3
"""Transactional installation and rollback of verified SMBKDV OTA files."""

from __future__ import annotations

import os
import shutil
import tempfile

from pathlib import Path


class ApplyError(Exception):
    """Raised when an update cannot be applied safely."""


# Archive path -> installation path, relative to install_root.
EXACT_FILES = {
    "dashboard/server.py": "opt/smbkdv-dashboard/server.py",
    "dashboard/index.html": "opt/smbkdv-dashboard/index.html",
    "smb-manager/backend/app/main.py": "opt/smb-manager/backend/app/main.py",
    "disk-agent/agent.py": "opt/smb-disk-agent/agent.py",
    "disk-agent/smb-disk-agent.service": "etc/systemd/system/smb-disk-agent.service",
    "network-agent/agent.py": "opt/smb-network-agent/agent.py",
    "network-config-agent/agent.py": "opt/smb-network-config-agent/agent.py",
    "network-config-agent/config.py": "opt/smb-network-config-agent/config.py",
    "network-config-agent/transaction.py": "opt/smb-network-config-agent/transaction.py",
    "network-config-agent/rollback.py": "opt/smb-network-config-agent/rollback.py",
    "updater/__init__.py": "opt/smbkdv-updater/updater/__init__.py",
    "updater/updater.py": "opt/smbkdv-updater/updater/updater.py",
    "updater/apply.py": "opt/smbkdv-updater/updater/apply.py",
    "updater/daemon.py": "opt/smbkdv-updater/updater/daemon.py",
    "updater/smbkdv-updater-self-update.service": "etc/systemd/system/smbkdv-updater-self-update.service",
    "updater/smbkdv-updater.service": "etc/systemd/system/smbkdv-updater.service",
}

ASSET_PREFIX = "dashboard/smb-manager-ui/assets/"
ASSET_DESTINATION = "opt/smbkdv-dashboard/smb-manager-ui/assets/"

SERVICE_BY_PREFIX = (
    ("dashboard/", "smbkdv-dashboard.service"),
    ("smb-manager/", "smb-manager.service"),
    ("disk-agent/", "smb-disk-agent.service"),
    ("network-agent/", "smb-network-agent.service"),
    ("network-config-agent/", "smb-network-config-agent.service"),
)


def _safe_relative_path(value: str) -> Path:
    path = Path(value)
    if path.is_absolute() or not value or any(
        part in {"", ".", ".."} for part in value.split("/")
    ):
        raise ApplyError(f"Unsafe update path: {value!r}")
    return path


def _destination_for(relative: str) -> Path:
    if relative in EXACT_FILES:
        return Path(EXACT_FILES[relative])

    if relative.startswith(ASSET_PREFIX):
        suffix = relative[len(ASSET_PREFIX):]
        _safe_relative_path(suffix)
        return Path(ASSET_DESTINATION + suffix)

    raise ApplyError(f"File is not allowed in an update: {relative}")


def _validate_staging(staging: Path) -> list[tuple[str, Path]]:
    if staging.is_symlink() or not staging.is_dir():
        raise ApplyError("Staging path must be a real directory")

    files: list[tuple[str, Path]] = []

    for current, dirs, names in os.walk(staging, followlinks=False):
        current_path = Path(current)

        for name in dirs:
            item = current_path / name
            if item.is_symlink():
                raise ApplyError(f"Symlink in update package: {item}")

        for name in names:
            item = current_path / name
            if item.is_symlink() or not item.is_file():
                raise ApplyError(f"Non-regular file in update package: {item}")

            relative = item.relative_to(staging).as_posix()
            _safe_relative_path(relative)
            _destination_for(relative)
            files.append((relative, item))

    if not files:
        raise ApplyError("Update package contains no files")

    return sorted(files)


def _check_destination_path(root: Path, relative: Path) -> Path:
    destination = root / relative
    parent = destination.parent

    # Refuse symlinked parents, including pre-existing installation paths.
    current = root
    for part in relative.parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise ApplyError(f"Symlink in installation path: {current}")
        if current.exists() and not current.is_dir():
            raise ApplyError(f"Installation parent is not a directory: {current}")

    if destination.is_symlink():
        raise ApplyError(f"Destination is a symlink: {destination}")

    return destination


def _atomic_copy(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)

    fd, temporary_name = tempfile.mkstemp(
        prefix=".smbkdv-update-",
        dir=destination.parent,
    )
    os.close(fd)
    temporary = Path(temporary_name)

    try:
        shutil.copyfile(source, temporary)
        mode = source.stat().st_mode & 0o777
        temporary.chmod(mode & 0o755)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def apply_update(
    staging_directory: Path,
    install_root: Path,
    backup_directory: Path,
    *,
    restart_services,
    health_check,
    allow_backup_inside_root: bool = False,
    commit_callback=None,
    progress_callback=None,
) -> list[str]:
    """Apply staged files; restore all originals if restart or health fails.

    Callers must verify the signed manifest and archive before calling this.
    The two callbacks are deliberately injected so tests never touch systemd.
    """
    staging = Path(staging_directory)
    root = Path(install_root)
    backup = Path(backup_directory)

    if root.is_symlink() or not root.is_dir():
        raise ApplyError("Installation root must be a real directory")

    root = root.resolve()

    # Check every existing path component before resolving it. This prevents
    # a backup path from being redirected through a symlink.
    backup_candidate = backup if backup.is_absolute() else Path.cwd() / backup
    for parent in reversed((backup_candidate, *backup_candidate.parents)):
        if parent.is_symlink():
            raise ApplyError(f"Backup path contains a symlink: {parent}")

    backup = backup_candidate.resolve()
    backup_inside_root = backup == root or backup.is_relative_to(root)

    if backup_inside_root and not allow_backup_inside_root:
        raise ApplyError("Backup directory must be outside installation root")

    if backup_inside_root:
        managed_directories = (
            "opt/smbkdv-dashboard",
            "opt/smb-manager",
            "opt/smb-disk-agent",
            "opt/smb-network-agent",
            "etc/systemd/system",
            "opt/smb-network-config-agent",
        )
        for relative in managed_directories:
            managed = root / relative
            if (
                backup == managed
                or backup.is_relative_to(managed)
                or managed.is_relative_to(backup)
            ):
                raise ApplyError(
                    "Backup directory overlaps an update-managed directory"
                )

    if backup.exists() and (not backup.is_dir() or any(backup.iterdir())):
        raise ApplyError("Backup directory must be empty")

    files = _validate_staging(staging)

    plan: list[tuple[str, Path, Path, Path | None]] = []
    services: set[str] = set()
    backup.mkdir(parents=True, exist_ok=True)

    # Prepare all backups before changing installed files.
    try:
        for archive_name, source in files:
            relative_destination = _destination_for(archive_name)
            destination = _check_destination_path(root, relative_destination)
            backup_file = backup / relative_destination

            if backup_file.exists() or backup_file.is_symlink():
                raise ApplyError(f"Backup file already exists: {backup_file}")

            original = None
            if destination.exists():
                if not destination.is_file():
                    raise ApplyError(
                        f"Destination is not a regular file: {destination}"
                    )
                backup_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(destination, backup_file)
                original = backup_file

            plan.append((archive_name, source, destination, original))

            for prefix, service in SERVICE_BY_PREFIX:
                if archive_name.startswith(prefix):
                    services.add(service)
                    break

    except Exception as exc:
        # No installed files have changed yet; discard incomplete backups.
        shutil.rmtree(backup, ignore_errors=True)
        if isinstance(exc, ApplyError):
            raise
        raise ApplyError(f"Could not prepare update backup: {exc}") from exc

    changed: list[tuple[Path, Path | None]] = []

    def report(phase: str, progress: int, message: str) -> None:
        if progress_callback is not None:
            try:
                progress_callback(phase, progress, message)
            except Exception:
                # Progress reporting must never interrupt a transactional update.
                pass

    try:
        report("applying", 35, "Applying verified update files")
        for _, source, destination, original in plan:
            _atomic_copy(source, destination)
            changed.append((destination, original))

        ordered_services = sorted(services)
        if ordered_services:
            report("restarting", 65, "Restarting updated system services")
            restart_services(ordered_services)

        report("health_check", 82, "Checking updated services")
        if health_check() is not True:
            raise ApplyError("Post-update health check failed")

        if commit_callback is not None:
            commit_callback()

        report("completed", 100, "Update installed and health checks passed")
        return ordered_services

    except Exception as exc:
        report("rollback", 88, f"Update failed; restoring previous files: {exc}")
        rollback_errors = []

        for destination, original in reversed(changed):
            try:
                if original is None:
                    destination.unlink(missing_ok=True)
                else:
                    _atomic_copy(original, destination)
            except Exception as rollback_exc:
                rollback_errors.append(str(rollback_exc))

        if services:
            try:
                restart_services(sorted(services))
            except Exception as rollback_exc:
                rollback_errors.append(str(rollback_exc))

        if rollback_errors:
            raise ApplyError(
                f"Update failed: {exc}; rollback errors: {'; '.join(rollback_errors)}"
            ) from exc

        if isinstance(exc, ApplyError):
            raise
        raise ApplyError(f"Update failed and was rolled back: {exc}") from exc
