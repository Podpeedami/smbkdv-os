#!/usr/bin/env python3
"""Standalone transactional OTA installer; deliberately imports no updater code."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path("/")
STATE = Path("/var/lib/smbkdv-updater")
TXN_DIR = STATE / "self-update"
JOURNAL = TXN_DIR / "transaction.json"
VERSION_FILE = Path("/etc/smbkdv/version")
EXACT = {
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
    "updater/self_update_helper.py": "usr/libexec/smbkdv-updater-helper",
    "updater/smbkdv-updater-self-update.service": "etc/systemd/system/smbkdv-updater-self-update.service",
    "updater/smbkdv-updater.service": "etc/systemd/system/smbkdv-updater.service",
}
ASSET_PREFIX = "dashboard/smb-manager-ui/assets/"
ASSET_DEST = "opt/smbkdv-dashboard/smb-manager-ui/assets/"
SERVICE_PREFIXES = (
    ("dashboard/", "smbkdv-dashboard.service"),
    ("smb-manager/", "smb-manager.service"),
    ("disk-agent/", "smb-disk-agent.service"),
    ("network-agent/", "smb-network-agent.service"),
    ("network-config-agent/", "smb-network-config-agent.service"),
    ("updater/", "smbkdv-updater.service"),
)
ALLOWED_SERVICES = {item[1] for item in SERVICE_PREFIXES}


class HelperError(RuntimeError):
    pass


def atomic_json(path: Path, data: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".json-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
        fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        Path(temporary).unlink(missing_ok=True)


def safe_destination(name: str) -> str:
    if name in EXACT:
        return EXACT[name]
    if name.startswith(ASSET_PREFIX):
        suffix = name[len(ASSET_PREFIX):]
        parts = suffix.split("/")
        if not suffix or any(part in {"", ".", ".."} for part in parts):
            raise HelperError("Unsafe dashboard asset path")
        return ASSET_DEST + suffix
    raise HelperError("Update file is not allowlisted: " + name)


def destination_path(relative: str) -> Path:
    parts = relative.split("/")
    allowed = set(EXACT.values())
    if relative.startswith(ASSET_DEST):
        allowed.add(relative)
    if relative not in allowed or any(p in {"", ".", ".."} for p in parts):
        raise HelperError("Journal destination is not allowlisted")
    current = ROOT
    for part in parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise HelperError("Symlink in destination path")
    target = ROOT / relative
    if target.is_symlink():
        raise HelperError("Destination is a symlink")
    return target


def collect_payload(payload: Path) -> list[tuple[str, Path]]:
    if payload.is_symlink() or not payload.is_dir():
        raise HelperError("Payload directory is unsafe")
    result = []
    for current, dirs, names in os.walk(payload, followlinks=False):
        base = Path(current)
        for directory in dirs:
            if (base / directory).is_symlink():
                raise HelperError("Payload contains a symlink directory")
        for name in names:
            source = base / name
            if source.is_symlink() or not source.is_file():
                raise HelperError("Payload contains a non-regular file")
            relative = source.relative_to(payload).as_posix()
            safe_destination(relative)
            result.append((relative, source))
    if not result:
        raise HelperError("Payload is empty")
    if any(name.startswith("updater/") for name, _ in result):
        required = {f"updater/{name}" for name in ("__init__.py", "updater.py", "apply.py", "daemon.py")}
        found = {name for name, _ in result}
        if not required.issubset(found):
            raise HelperError("Self-update payload must contain all updater modules")
    return sorted(result)


def atomic_copy(source: Path, destination: Path) -> None:
    destination.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    for parent in [destination.parent, *destination.parent.parents]:
        if parent == Path("/"):
            break
        if parent.is_symlink():
            raise HelperError("Symlink appeared in destination path")
    fd, temporary = tempfile.mkstemp(prefix=".smbkdv-", dir=destination.parent)
    try:
        with os.fdopen(fd, "wb") as output, source.open("rb") as input_file:
            shutil.copyfileobj(input_file, output)
            output.flush()
            os.fsync(output.fileno())
        helper_destination = ROOT / "usr/libexec/smbkdv-updater-helper"
        mode = (
            0o755
            if destination == helper_destination
            else (0o755 if source.stat().st_mode & 0o111 else 0o644)
        )
        os.chmod(temporary, mode)
        os.replace(temporary, destination)
        fd = os.open(destination.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        Path(temporary).unlink(missing_ok=True)


def daemon_reload() -> None:
    result = subprocess.run(
        ["/usr/bin/systemctl", "daemon-reload"],
        capture_output=True, text=True, timeout=30, check=False,
    )
    if result.returncode:
        raise HelperError("systemctl daemon-reload failed: " + result.stderr[-400:])


def restart(services: list[str]) -> None:
    import urllib.error
    import urllib.request

    if services:
        daemon_reload()

    for service in services:
        if service not in ALLOWED_SERVICES:
            raise HelperError("Refusing to restart an unapproved service")
        result = subprocess.run(
            ["/usr/bin/systemctl", "restart", service],
            capture_output=True, text=True, timeout=90, check=False,
        )
        if result.returncode:
            raise HelperError("Restart failed for " + service + ": " + result.stderr[-400:])
        result = subprocess.run(
            ["/usr/bin/systemctl", "is-active", "--quiet", service],
            timeout=10, check=False,
        )
        if result.returncode:
            raise HelperError("Service is not active after restart: " + service)

    checks = []
    if "smbkdv-dashboard.service" in services:
        checks.append(("http://127.0.0.1/healthz", b"ok"))
    if "smb-manager.service" in services:
        checks.append(("http://127.0.0.1:8082/", None))
    for url, expected_body in checks:
        deadline = time.monotonic() + 30
        while True:
            try:
                request = urllib.request.Request(url, headers={"Connection": "close"})
                with urllib.request.urlopen(request, timeout=5) as response:
                    body = response.read(64).strip()
                    if response.status == 200 and (
                        expected_body is None or body == expected_body
                    ):
                        break
                    raise HelperError("HTTP health check returned an unexpected response: " + url)
            except (OSError, urllib.error.URLError, TimeoutError) as exc:
                if time.monotonic() >= deadline:
                    raise HelperError("HTTP health check timed out: " + url) from exc
                time.sleep(1)


def read_json(path: Path) -> dict:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 65536:
        raise HelperError("Unsafe or missing metadata: " + str(path))
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise HelperError("Invalid metadata: " + str(path))
    return data


def write_metadata(path: Path, data: dict) -> None:
    atomic_json(path, data)


def recover(*, restart_services: bool = False) -> str:
    if not JOURNAL.exists() and not JOURNAL.is_symlink():
        backup_root = TXN_DIR / "backup"
        if backup_root.is_symlink():
            raise HelperError("Orphan transaction backup path is unsafe")
        if backup_root.exists():
            if not backup_root.is_dir():
                raise HelperError("Orphan transaction backup is not a directory")
            shutil.rmtree(backup_root)
        request_path = STATE / "self-update-request.json"
        if request_path.exists() or request_path.is_symlink():
            request = read_json(request_path)
            request_path.unlink()
            plan_id = request.get("plan_id")
            job_id = request.get("job_id")
            if isinstance(plan_id, str) and re.fullmatch(r"[0-9a-f]{32}", plan_id):
                plan_path = STATE / plan_id / "plan.json"
                if plan_path.is_file() and not plan_path.is_symlink():
                    plan = read_json(plan_path)
                    if plan.get("status") == "installing":
                        plan["status"] = "failed"
                        write_metadata(plan_path, plan)
            if isinstance(job_id, str) and re.fullmatch(r"[0-9a-f]{32}", job_id):
                job_path = STATE / "jobs" / job_id / "job.json"
                if job_path.is_file() and not job_path.is_symlink():
                    job = read_json(job_path)
                    job.update({
                        "status": "failed", "phase": "self_update_interrupted",
                        "progress": 100, "message": "Self-update helper did not start.",
                        "error": "Self-update handoff was interrupted before the transaction began.",
                        "finished_at": int(time.time()), "updated_at": int(time.time()),
                    })
                    write_metadata(job_path, job)
        return "clean"
    data = read_json(JOURNAL)
    if data.get("schema") != 1 or data.get("phase") not in {"applying", "committed", "rolled_back"}:
        raise HelperError("Invalid transaction journal")
    if data["phase"] == "rolled_back":
        backup_root = TXN_DIR / "backup"
        if backup_root.is_symlink():
            raise HelperError("Rolled-back transaction backup path is unsafe")
        if backup_root.exists():
            shutil.rmtree(backup_root)
        JOURNAL.unlink(missing_ok=True)
        (STATE / "self-update-request.json").unlink(missing_ok=True)
        return "rolled_back"
    if data["phase"] == "committed":
        plan_id = data.get("plan_id")
        job_id = data.get("job_id")
        version = data.get("version")
        if isinstance(plan_id, str) and re.fullmatch(r"[0-9a-f]{32}", plan_id):
            plan_path = STATE / plan_id / "plan.json"
            if plan_path.is_file() and not plan_path.is_symlink():
                plan = read_json(plan_path)
                plan["status"] = "installed"
                write_metadata(plan_path, plan)
        if isinstance(job_id, str) and re.fullmatch(r"[0-9a-f]{32}", job_id):
            job_path = STATE / "jobs" / job_id / "job.json"
            if job_path.is_file() and not job_path.is_symlink():
                job = read_json(job_path)
                job.update({
                    "status": "succeeded", "phase": "installed", "progress": 100,
                    "message": "Update installed and transaction committed.",
                    "result": {"ok": True, "phase": "installed", "version": version},
                    "error": None, "finished_at": int(time.time()),
                    "updated_at": int(time.time()),
                })
                write_metadata(job_path, job)
        backup_root = TXN_DIR / "backup"
        if backup_root.is_symlink():
            raise HelperError("Committed transaction backup path is unsafe")
        if backup_root.exists():
            shutil.rmtree(backup_root)
        JOURNAL.unlink(missing_ok=True)
        (STATE / "self-update-request.json").unlink(missing_ok=True)
        return "committed"
    entries = data.get("entries")
    services = data.get("services")
    if not isinstance(entries, list) or not isinstance(services, list):
        raise HelperError("Invalid transaction journal entries")
    backup_root = TXN_DIR / "backup"
    if backup_root.is_symlink() or not backup_root.is_dir():
        raise HelperError("Transaction backup directory is unsafe")
    restored = set()
    for entry in reversed(entries):
        if not isinstance(entry, dict) or set(entry) != {"destination", "backup", "existed"}:
            raise HelperError("Invalid rollback entry")
        target = destination_path(entry["destination"])
        backup = entry["backup"]
        if not isinstance(backup, str) or re.fullmatch(r"[0-9]{6}\.bak", backup) is None:
            raise HelperError("Invalid backup filename")
        if type(entry["existed"]) is not bool:
            raise HelperError("Invalid backup state")
        saved = backup_root / backup
        if entry["existed"]:
            if saved.is_symlink() or not saved.is_file():
                raise HelperError("Rollback copy is missing")
            atomic_copy(saved, target)
        else:
            target.unlink(missing_ok=True)
        for prefix, service in SERVICE_PREFIXES:
            if entry["destination"].startswith({
                "smbkdv-dashboard.service": "opt/smbkdv-dashboard/",
                "smb-manager.service": "opt/smb-manager/",
                "smb-disk-agent.service": "opt/smb-disk-agent/",
                "smb-network-agent.service": "opt/smb-network-agent/",
                "smb-network-config-agent.service": "opt/smb-network-config-agent/",
                "smbkdv-updater.service": "opt/smbkdv-updater/",
            }[service]):
                restored.add(service)
    old_version = data.get("old_version")
    if old_version is not None:
        temp = TXN_DIR / "old-version"
        temp.write_text(old_version, encoding="utf-8")
        atomic_copy(temp, VERSION_FILE)
        temp.unlink(missing_ok=True)
    else:
        VERSION_FILE.unlink(missing_ok=True)
    if restart_services:
        ordinary_restored = sorted(restored - {"smbkdv-updater.service"})
        if ordinary_restored:
            restart(ordinary_restored)
    plan_id = data.get("plan_id")
    job_id = data.get("job_id")
    if isinstance(plan_id, str) and re.fullmatch(r"[0-9a-f]{32}", plan_id):
        plan_path = STATE / plan_id / "plan.json"
        if plan_path.is_file() and not plan_path.is_symlink():
            plan = read_json(plan_path)
            if plan.get("status") == "installing":
                plan["status"] = "failed"
                write_metadata(plan_path, plan)
    if isinstance(job_id, str) and re.fullmatch(r"[0-9a-f]{32}", job_id):
        job_path = STATE / "jobs" / job_id / "job.json"
        if job_path.is_file() and not job_path.is_symlink():
            job = read_json(job_path)
            job.update({
                "status": "failed", "phase": "self_update_rolled_back",
                "progress": 100, "message": "Interrupted self-update was rolled back.",
                "error": "The transaction did not reach its committed phase.",
                "finished_at": int(time.time()), "updated_at": int(time.time()),
            })
            write_metadata(job_path, job)
    if restart_services and "smbkdv-updater.service" in restored:
        restart(["smbkdv-updater.service"])
    data["phase"] = "rolled_back"
    atomic_json(JOURNAL, data)
    shutil.rmtree(backup_root)
    JOURNAL.unlink(missing_ok=True)
    (STATE / "self-update-request.json").unlink(missing_ok=True)
    return "rolled_back"


def cleanup_previous_transaction() -> None:
    """Finish or roll back stale transactions before starting a new install."""
    if JOURNAL.exists() or JOURNAL.is_symlink():
        recover()
        return

    # Do not call recover() when there is no journal: the current install request
    # may already exist and must not be mistaken for an interrupted handoff.
    backup_root = TXN_DIR / "backup"
    if backup_root.is_symlink():
        raise HelperError("Orphan transaction backup path is unsafe")
    if backup_root.exists():
        if not backup_root.is_dir():
            raise HelperError("Orphan transaction backup is not a directory")
        shutil.rmtree(backup_root)


def install(plan_id: str, job_id: str, version: str) -> None:
    if re.fullmatch(r"[0-9a-f]{32}", plan_id or "") is None:
        raise HelperError("Invalid plan ID")
    if re.fullmatch(r"[0-9a-f]{32}", job_id or "") is None:
        raise HelperError("Invalid job ID")
    if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version or "") is None:
        raise HelperError("Invalid target version")
    plan_dir = STATE / plan_id
    plan_path = plan_dir / "plan.json"
    plan = read_json(plan_path)
    job_path = STATE / "jobs" / job_id / "job.json"
    job = read_json(job_path)
    if plan.get("status") != "installing" or plan.get("version") != version:
        raise HelperError("Plan is not in the expected installing state")
    if job.get("job_id") != job_id:
        raise HelperError("Install job does not match request")
    payload = plan_dir / "payload"
    files = collect_payload(payload)
    TXN_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    if TXN_DIR.is_symlink():
        raise HelperError("Transaction directory is unsafe")
    cleanup_previous_transaction()
    backup_root = TXN_DIR / "backup"
    if backup_root.exists() or backup_root.is_symlink():
        raise HelperError("A previous transaction backup exists")
    backup_root.mkdir(mode=0o700)
    if VERSION_FILE.is_symlink() or (
        VERSION_FILE.exists() and not VERSION_FILE.is_file()
    ):
        raise HelperError("Installed version file is unsafe")
    old_version = VERSION_FILE.read_text(encoding="utf-8") if VERSION_FILE.is_file() else None
    entries = []
    services = set()
    try:
        for index, (name, source) in enumerate(files):
            relative = safe_destination(name)
            target = destination_path(relative)
            existed = target.exists()
            backup_name = f"{index:06d}.bak"
            if existed:
                if not target.is_file() or target.is_symlink():
                    raise HelperError("Unsafe existing destination")
                backup = backup_root / backup_name
                shutil.copy2(target, backup)
                with backup.open("rb") as stream:
                    os.fsync(stream.fileno())
            entries.append({"destination": relative, "backup": backup_name, "existed": existed})
            for prefix, service in SERVICE_PREFIXES:
                if name.startswith(prefix):
                    services.add(service)
                    break
        backup_fd = os.open(backup_root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(backup_fd)
        finally:
            os.close(backup_fd)
        journal = {
            "schema": 1, "phase": "applying", "plan_id": plan_id,
            "job_id": job_id, "version": version, "old_version": old_version,
            "entries": entries, "services": sorted(services),
        }
        atomic_json(JOURNAL, journal)
        for (_, source), entry in zip(files, entries):
            atomic_copy(source, destination_path(entry["destination"]))
        version_temp = TXN_DIR / "new-version"
        version_temp.write_text(version + "\n", encoding="utf-8")
        atomic_copy(version_temp, VERSION_FILE)
        version_temp.unlink(missing_ok=True)
        ordinary_services = sorted(services - {"smbkdv-updater.service"})
        # If updater is the only service in this payload, restart() has no
        # ordinary services to process, so reload systemd explicitly before
        # restarting the updater with its newly installed unit.
        if "smbkdv-updater.service" in services and not ordinary_services:
            daemon_reload()
        restart(ordinary_services)
        plan["status"] = "installed"
        write_metadata(plan_path, plan)
        job.update({
            "status": "succeeded", "phase": "installed", "progress": 100,
            "message": "Update installed and health checks passed.",
            "result": {"ok": True, "phase": "installed", "version": version},
            "error": None, "finished_at": int(time.time()), "updated_at": int(time.time()),
        })
        write_metadata(job_path, job)
        journal["phase"] = "committed"
        atomic_json(JOURNAL, journal)
        if "smbkdv-updater.service" in services:
            try:
                subprocess.run(
                    ["/usr/bin/systemctl", "restart", "smbkdv-updater.service"],
                    timeout=90, check=True,
                )
            except Exception:
                journal["phase"] = "applying"
                atomic_json(JOURNAL, journal)
                raise
        # The recovery unit may already have completed at boot (RemainAfterExit).
        # Finalize here so the next OTA does not inherit this transaction's backup.
        recover()
    except Exception:
        if JOURNAL.exists():
            recover(restart_services=True)
        raise


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("recover", "install"))
    args = parser.parse_args()
    try:
        if args.action == "recover":
            print(recover())
        else:
            request_path = STATE / "self-update-request.json"
            request = read_json(request_path)
            try:
                install(request.get("plan_id"), request.get("job_id"), request.get("version"))
            except Exception as exc:
                plan_id = request.get("plan_id")
                job_id = request.get("job_id")
                if isinstance(plan_id, str) and re.fullmatch(r"[0-9a-f]{32}", plan_id):
                    plan_path = STATE / plan_id / "plan.json"
                    if plan_path.is_file() and not plan_path.is_symlink():
                        plan = read_json(plan_path)
                        if plan.get("status") == "installing":
                            plan["status"] = "failed"
                            write_metadata(plan_path, plan)
                if isinstance(job_id, str) and re.fullmatch(r"[0-9a-f]{32}", job_id):
                    job_path = STATE / "jobs" / job_id / "job.json"
                    if job_path.is_file() and not job_path.is_symlink():
                        job = read_json(job_path)
                        job.update({
                            "status": "failed", "phase": "self_update_failed",
                            "progress": 100, "message": "Isolated updater self-update failed.",
                            "error": str(exc), "finished_at": int(time.time()),
                            "updated_at": int(time.time()),
                        })
                        write_metadata(job_path, job)
                request_path.unlink(missing_ok=True)
                raise
            request_path.unlink(missing_ok=True)
            print("installed")
        return 0
    except Exception as exc:
        print("updater helper: " + str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
