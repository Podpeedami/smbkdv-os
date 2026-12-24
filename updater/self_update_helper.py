#!/usr/bin/env python3
"""Independent transactional helper for SMBKDV updater self-replacement."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from updater.apply import (
    _atomic_copy,
    _check_destination_path,
    _destination_for,
    _validate_staging,
)

STATE = Path("/var/lib/smbkdv-updater/self-update")
JOURNAL = STATE / "transaction.json"
ROOT = Path("/")
VERSION = ROOT / "etc/smbkdv/version"
SERVICES = {
    "dashboard/": "smbkdv-dashboard.service",
    "smb-manager/": "smb-manager.service",
    "disk-agent/": "smb-disk-agent.service",
    "network-agent/": "smb-network-agent.service",
    "network-config-agent/": "smb-network-config-agent.service",
    "updater/": "smbkdv-updater.service",
}


class HelperError(RuntimeError):
    pass


def _atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".txn-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(name, 0o600)
        os.replace(name, path)
        dfd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        Path(name).unlink(missing_ok=True)


def _read_journal() -> dict:
    if JOURNAL.is_symlink() or not JOURNAL.is_file():
        raise HelperError("Transaction journal is missing or unsafe")
    data = json.loads(JOURNAL.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or data.get("schema") != 1
            or data.get("phase") not in {"applying", "committed"}
            or not isinstance(data.get("entries"), list)
            or not isinstance(data.get("services"), list)):
        raise HelperError("Transaction journal is invalid")
    return data


def _restart(services: list[str]) -> None:
    for service in services:
        if service not in set(SERVICES.values()):
            raise HelperError("Refusing to restart an unapproved service")
        result = subprocess.run(
            ["/usr/bin/systemctl", "restart", service],
            capture_output=True, text=True, timeout=90, check=False,
        )
        if result.returncode:
            raise HelperError(f"Could not restart {service}: {result.stderr[-500:]}")
    for service in services:
        result = subprocess.run(
            ["/usr/bin/systemctl", "is-active", "--quiet", service],
            timeout=10, check=False,
        )
        if result.returncode:
            raise HelperError(f"Service health check failed: {service}")


def recover() -> str:
    if not JOURNAL.exists():
        return "clean"
    data = _read_journal()
    if data["phase"] == "committed":
        return "committed"
    backup_root = STATE / "backup"
    if backup_root.is_symlink() or not backup_root.is_dir():
        raise HelperError("Transaction backup directory is unsafe")
    restored_services = set()
    for entry in reversed(data["entries"]):
        if (not isinstance(entry, dict)
                or set(entry) != {"destination", "backup", "existed"}
                or not isinstance(entry["destination"], str)
                or not isinstance(entry["backup"], str)
                or type(entry["existed"]) is not bool):
            raise HelperError("Invalid transaction entry")
        relative = Path(entry["destination"])
        if relative.is_absolute() or any(p in {"", ".", ".."} for p in relative.parts):
            raise HelperError("Unsafe destination in transaction journal")
        backup_name = entry["backup"]
        if Path(backup_name).name != backup_name:
            raise HelperError("Unsafe backup name in transaction journal")
        destination = ROOT / relative
        if entry["existed"]:
            saved = backup_root / backup_name
            if saved.is_symlink() or not saved.is_file():
                raise HelperError("Required rollback copy is missing")
            _atomic_copy(saved, destination)
        else:
            if destination.is_symlink():
                raise HelperError("Refusing to remove a symlink during rollback")
            destination.unlink(missing_ok=True)
        for prefix, service in SERVICES.items():
            if str(relative).startswith({
                "smbkdv-dashboard.service": "opt/smbkdv-dashboard/",
                "smb-manager.service": "opt/smb-manager/",
                "smb-disk-agent.service": "opt/smb-disk-agent/",
                "smb-network-agent.service": "opt/smb-network-agent/",
                "smb-network-config-agent.service": "opt/smb-network-config-agent/",
                "smbkdv-updater.service": "opt/smbkdv-updater/",
            }[service]):
                restored_services.add(service)
    if VERSION.is_file() and not VERSION.is_symlink() and data.get("old_version") is not None:
        VERSION.write_text(data["old_version"], encoding="utf-8")
    if restored_services:
        _restart(sorted(restored_services))
    JOURNAL.unlink(missing_ok=True)
    shutil.rmtree(backup_root, ignore_errors=True)
    return "rolled_back"


def install(payload: Path, version: str) -> None:
    if not payload.is_dir() or payload.is_symlink():
        raise HelperError("Payload directory is unsafe")
    if not __import__("re").fullmatch(r"[0-9]+\\.[0-9]+\\.[0-9]+", version):
        raise HelperError("Invalid target version")
    if JOURNAL.exists():
        recover()
    files = _validate_staging(payload)
    services = set()
    backup_root = STATE / "backup"
    if backup_root.exists() or backup_root.is_symlink():
        raise HelperError("A previous backup directory exists")
    backup_root.mkdir(mode=0o700, parents=True)
    old_version = VERSION.read_text(encoding="utf-8") if VERSION.is_file() else None
    entries = []
    try:
        for index, (archive_name, source) in enumerate(files):
            relative = _destination_for(archive_name)
            destination = _check_destination_path(ROOT, relative)
            backup_name = f"{index:06d}.bak"
            existed = destination.exists()
            if existed:
                if destination.is_symlink() or not destination.is_file():
                    raise HelperError("Unsafe existing destination")
                saved = backup_root / backup_name
                saved.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(destination, saved)
                with saved.open("rb") as stream:
                    os.fsync(stream.fileno())
            entries.append({
                "destination": relative.as_posix(),
                "backup": backup_name,
                "existed": existed,
            })
            for prefix, service in SERVICES.items():
                if archive_name.startswith(prefix):
                    services.add(service)
                    break
        journal = {
            "schema": 1, "phase": "applying", "version": version,
            "old_version": old_version, "entries": entries,
            "services": sorted(services), "created_at": int(time.time()),
        }
        _atomic_json(JOURNAL, journal)
        for (_, source), entry in zip(files, entries):
            _atomic_copy(source, ROOT / entry["destination"])
        VERSION.parent.mkdir(parents=True, exist_ok=True)
        VERSION.write_text(version + "\\n", encoding="utf-8")
        _restart(sorted(services))
        journal["phase"] = "committed"
        _atomic_json(JOURNAL, journal)
    except Exception:
        if JOURNAL.exists():
            recover()
        raise


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("recover", "install"))
    parser.add_argument("--payload", type=Path)
    parser.add_argument("--version")
    args = parser.parse_args()
    try:
        if args.action == "recover":
            print(recover())
        else:
            if args.payload is None or args.version is None:
                raise HelperError("install requires --payload and --version")
            install(args.payload, args.version)
            print("installed")
        return 0
    except Exception as exc:
        print(f"updater helper: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
