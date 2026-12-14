#!/usr/bin/env python3
"""Install the complete native SMBKDV stack into an offline Debian target root."""
from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable

SMB_MANAGER_REF = "934152a18099bcf9d25c129963c9c040765aad5c"


def _run(run: Callable[..., Any], argv: list[str], *, env: dict[str, str] | None = None) -> Any:
    return run(
        argv, check=True, text=True, encoding="utf-8", errors="replace",
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
    )


def _copy_tree(source: Path, destination: Path) -> None:
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, destination, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", "node_modules"))


def install_native_stack(
    root: Path,
    provisioning: Path,
    username: str,
    password_hash: str,
    *,
    run: Callable[..., Any] = subprocess.run,
    progress: Callable[[int, str], None] | None = None,
) -> None:
    """Install SMB Manager, Samba, disk agent and dashboard before first reboot."""
    root = Path(root)
    provisioning = Path(provisioning)

    def report(percent: int, message: str) -> None:
        if progress:
            progress(percent, message)

    archive = provisioning / "smb-manager-source.tar.gz"
    web_source = provisioning / "web"
    dashboard_unit = provisioning / "smbkdv-dashboard.service"
    if not archive.is_file() or not web_source.joinpath("server.py").is_file() or not dashboard_unit.is_file():
        raise RuntimeError("native SMB Manager provisioning bundle is incomplete")

    report(42, "Установка пакетов Samba, Python и Node.js")
    env = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
    _run(run, ["chroot", str(root), "apt-get", "update"], env=env)
    _run(run, [
        "chroot", str(root), "apt-get", "install", "-y", "--no-install-recommends",
        "acl", "ca-certificates", "curl", "gdisk", "e2fsprogs", "iproute2",
        "nodejs", "npm", "parted", "python3", "python3-venv", "samba",
        "samba-common-bin", "smbclient", "util-linux", "openssl",
        "docker.io", "docker-compose", "libcrypt1",
    ], env=env)

    report(52, "Подготовка исходников SMB Manager")
    with tempfile.TemporaryDirectory(prefix="smbkdv-native-") as temp_name:
        source = Path(temp_name) / "smb-manager"
        source.mkdir()
        _run(run, ["tar", "-xzf", str(archive), "--strip-components=1", "-C", str(source)])
        app = root / "opt/smb-manager"
        app.mkdir(parents=True, exist_ok=True)
        _copy_tree(source / "backend", app / "backend")
        _copy_tree(source / "scripts", app / "scripts")
        _copy_tree(source / "disk-agent", root / "opt/smb-disk-agent")
        _copy_tree(source / "systemd", Path(temp_name) / "systemd")
        _copy_tree(source / "frontend", Path(temp_name) / "frontend")

        report(60, "Сборка веб-интерфейса SMB Manager")
        frontend = Path(temp_name) / "frontend"
        target_frontend = root / "tmp/smbkdv-frontend"
        _copy_tree(frontend, target_frontend)
        # Run npm in the target root while preserving a deterministic working directory.
        _run(run, ["chroot", str(root), "/bin/sh", "-c",
                   "cd /tmp/smbkdv-frontend && npm install --no-audit --no-fund && npm run build"],
             env=env)
        dist = root / "tmp/smbkdv-frontend/dist"
        if not dist.is_dir():
            raise RuntimeError("SMB Manager frontend build did not create dist/")
        _copy_tree(dist, app / "frontend")
        shutil.rmtree(root / "tmp/smbkdv-frontend", ignore_errors=True)

        report(70, "Установка Python-зависимостей SMB Manager")
        _run(run, ["chroot", str(root), "python3", "-m", "venv", "/opt/smb-manager/venv"])
        _run(run, ["chroot", str(root), "/opt/smb-manager/venv/bin/pip",
                   "install", "--disable-pip-version-check", "--no-cache-dir",
                   "-r", "/opt/smb-manager/backend/requirements.txt"], env=env)

        report(80, "Установка служб systemd и дискового агента")
        systemd = Path(temp_name) / "systemd"
        for name in (
            "smb-manager-prepare.service", "smb-manager.service",
        ):
            shutil.copy2(systemd / name, root / "etc/systemd/system" / name)
        manager_unit = root / "etc/systemd/system/smb-manager.service"
        manager_text = manager_unit.read_text(encoding="utf-8")
        manager_text = manager_text.replace("--host 0.0.0.0", "--host 127.0.0.1")
        manager_unit.write_text(manager_text, encoding="utf-8")
        dropin = systemd / "smbd.service.d/smb-manager.conf"
        dropin_target = root / "etc/systemd/system/smbd.service.d/smb-manager.conf"
        dropin_target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(dropin, dropin_target)
        for name in ("smb-disk-agent.service", "smb-disk-mount-root.service"):
            shutil.copy2(source / "disk-agent" / name, root / "etc/systemd/system" / name)
        agent = root / "opt/smb-disk-agent/agent.py"
        agent.chmod(0o755)
        (root / "opt/smb-manager/scripts/prepare-host.py").chmod(0o755)

    report(86, "Настройка панели управления и пароля администратора")
    app_root = root / "opt/smbkdv"
    for relative in ("samba", "samba-lib", "state"):
        (app_root / relative).mkdir(parents=True, exist_ok=True)
    (root / "mnt/samba").mkdir(parents=True, exist_ok=True)
    (root / "mnt/smb-manager").mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(32)
    server_name = "SMBKDV"
    env_text = (
        f"ADMIN_TOKEN={token}\n"
        f"ADMIN_USER={username}\n"
        f"ADMIN_PASSWORD_HASH={password_hash}\n"
        f"SMB_SERVER_NAME={server_name}\n"
        "WEB_PORT=8082\n"
    )
    env_file = app_root / ".env"
    env_file.write_text(env_text, encoding="utf-8")
    os.chmod(env_file, 0o600)

    dashboard = root / "opt/smbkdv-dashboard"
    _copy_tree(web_source, dashboard)
    shutil.copy2(dashboard_unit, root / "etc/systemd/system/smbkdv-dashboard.service")
    (dashboard / "server.py").chmod(0o755)

    report(91, "Включение системных служб")
    _run(run, ["systemctl", f"--root={root}", "enable",
               "ssh.service", "systemd-networkd.service",
               "systemd-networkd-wait-online.service",
               "smb-disk-mount-root.service", "smb-disk-agent.service",
               "smb-manager-prepare.service", "smbd.service", "nmbd.service",
               "smb-manager.service", "smbkdv-dashboard.service", "docker.service"])
    report(96, "Проверка установленной конфигурации")
    # Keep the generated token private and do not print it to installer logs.
    if env_file.stat().st_mode & 0o077:
        raise RuntimeError("administrator environment file permissions are too broad")
    report(98, "Службы SMBKDV OS установлены и готовы к первому запуску")
