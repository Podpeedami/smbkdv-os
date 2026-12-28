#!/usr/bin/env python3
"""Verify and install the signed one-time updater bootstrap package."""
import hashlib
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import urlopen

ROOT = Path("/opt/smbkdv-bootstrap")
MANIFEST = ROOT / "manifest.json"
SIGNATURE = ROOT / "manifest.sig"
PUBLIC_KEY = Path("/etc/smbkdv/ota-public.pem")
BACKUP_ROOT = Path("/var/lib/smbkdv-updater/bootstrap-backups")
SOCKET_PATH = Path("/run/smbkdv-updater/updater.sock")

FILES = {
    "updater/apply.py": Path("/opt/smbkdv-updater/updater/apply.py"),
    "updater/daemon.py": Path("/opt/smbkdv-updater/updater/daemon.py"),
    "updater/self_update_helper.py": Path("/usr/libexec/smbkdv-updater-helper"),
    "systemd/smbkdv-updater.service": Path("/etc/systemd/system/smbkdv-updater.service"),
}


def run(args):
    subprocess.run(args, check=True)


def verify():
    if ROOT.is_symlink() or not ROOT.is_dir():
        raise RuntimeError("Bootstrap staging directory is unsafe")
    if MANIFEST.is_symlink() or SIGNATURE.is_symlink():
        raise RuntimeError("Bootstrap metadata must not be symlinks")
    run([
        "openssl", "pkeyutl", "-verify", "-pubin",
        "-inkey", str(PUBLIC_KEY), "-rawin",
        "-in", str(MANIFEST), "-sigfile", str(SIGNATURE),
    ])
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    if data.get("schema_version") != 1 or data.get("purpose") != "updater-bootstrap":
        raise RuntimeError("Unsupported bootstrap manifest")
    expected = set(FILES) | {"bootstrap.py"}
    hashes = data.get("files")
    if not isinstance(hashes, dict) or set(hashes) != expected:
        raise RuntimeError("Unexpected bootstrap file list")
    for name in sorted(expected):
        source = ROOT / name
        if source.is_symlink() or not source.is_file():
            raise RuntimeError(f"Invalid source file: {name}")
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        if digest != hashes[name]:
            raise RuntimeError(f"SHA256 mismatch: {name}")
    print("Bootstrap signature and all SHA256 checks: OK")
    return data


def _copy_atomically(source, target, mode):
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".smbkdv-bootstrap-", dir=target.parent)
    os.close(fd)
    temporary = Path(temp_name)
    try:
        shutil.copyfile(source, temporary)
        os.chown(temporary, 0, 0)
        os.chmod(temporary, mode)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def install():
    if BACKUP_ROOT.is_symlink():
        raise RuntimeError("Backup root must not be a symlink")
    BACKUP_ROOT.mkdir(parents=True, mode=0o700, exist_ok=True)
    if not BACKUP_ROOT.is_dir():
        raise RuntimeError("Backup root is not a directory")
    os.chmod(BACKUP_ROOT, 0o700)

    old_exists = {}
    for name, target in FILES.items():
        if target.is_symlink() or (target.exists() and not target.is_file()):
            raise RuntimeError(f"Unsafe existing target: {target}")
        if not target.parent.is_dir():
            raise RuntimeError(f"Target parent directory is missing: {target.parent}")
        old_exists[name] = target.exists()

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup = BACKUP_ROOT / stamp
    backup.mkdir(mode=0o700)
    for name, target in FILES.items():
        if old_exists[name]:
            saved = backup / name
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, saved)
    (backup / "old-files.json").write_text(
        json.dumps(old_exists, indent=2) + "\n", encoding="utf-8"
    )

    try:
        for name, target in FILES.items():
            mode = 0o755 if name == "updater/self_update_helper.py" else 0o644
            _copy_atomically(ROOT / name, target, mode)

        run(["systemctl", "daemon-reload"])
        run(["systemctl", "restart", "smbkdv-updater.service"])

        deadline = time.monotonic() + 30
        status = None
        while time.monotonic() < deadline:
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                    client.settimeout(3)
                    client.connect(str(SOCKET_PATH))
                    client.sendall(b'{"action":"status"}\\n')
                    response = b""
                    while not response.endswith(b"\\n"):
                        chunk = client.recv(4096)
                        if not chunk:
                            break
                        response += chunk
                status = json.loads(response.decode("utf-8"))
                if status.get("ok") is True and status.get("trusted_key_configured") is True:
                    break
            except Exception:
                time.sleep(1)
        else:
            raise RuntimeError(f"Updater socket health check failed: {status}")

        with urlopen("http://127.0.0.1:8082/", timeout=5) as response:
            if response.status != 200:
                raise RuntimeError(f"SMB Manager HTTP status: {response.status}")

        if subprocess.run(
            ["systemctl", "is-active", "--quiet", "smbkdv-updater.service"]
        ).returncode != 0:
            raise RuntimeError("Updater service is not active")

        print(f"BOOTSTRAP SUCCESS. Backup: {backup}")
        print(json.dumps(status, ensure_ascii=False, indent=2))
    except Exception:
        print("Bootstrap failed; restoring previous files.", file=sys.stderr)
        previous = json.loads((backup / "old-files.json").read_text(encoding="utf-8"))
        for name, target in FILES.items():
            saved = backup / name
            if previous[name] and saved.is_file():
                shutil.copy2(saved, target)
            elif not previous[name]:
                target.unlink(missing_ok=True)
        subprocess.run(["systemctl", "daemon-reload"], check=False)
        subprocess.run(["systemctl", "restart", "smbkdv-updater.service"], check=False)
        raise


if __name__ == "__main__":
    if os.geteuid() != 0:
        raise SystemExit("Run as root: sudo python3 /opt/smbkdv-bootstrap/bootstrap.py")
    verify()
    install()
