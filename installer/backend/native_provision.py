#!/usr/bin/env python3
"""Install the complete native SMBKDV stack into an offline Debian target root."""
from __future__ import annotations

import os
import re
import secrets
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable

SMB_MANAGER_REF = "c987bddefe235852df768995b024d2b6eddbc4d9"


def _run(run: Callable[..., Any], argv: list[str], *, env: dict[str, str] | None = None) -> Any:
    try:
        return run(
            argv, check=True, text=True, encoding="utf-8", errors="replace",
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
        )
    except subprocess.CalledProcessError as exc:
        stdout = (exc.stdout or "").strip().splitlines()
        stderr = (exc.stderr or "").strip().splitlines()
        details = []
        if stdout:
            details.append("stdout (last 80 lines):\\n" + "\\n".join(stdout[-80:]))
        if stderr:
            details.append("stderr (last 120 lines):\\n" + "\\n".join(stderr[-120:]))
        command = " ".join(str(part) for part in (exc.cmd if isinstance(exc.cmd, (list, tuple)) else [exc.cmd]))
        suffix = "\\n\\n" + "\\n\\n".join(details) if details else "\\nNo stdout/stderr was captured."
        raise RuntimeError(
            f"Command failed with exit status {exc.returncode}: {command}{suffix}"
        ) from exc


def _copy_tree(source: Path, destination: Path) -> None:
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, destination, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", "node_modules"))




def _ensure_debian_apt_sources(root: Path) -> bool:
    """Seed official Debian repositories in the installed target when none exist."""
    apt_dir = root / "etc/apt"
    sources_list = apt_dir / "sources.list"
    sources_dir = apt_dir / "sources.list.d"
    if sources_list.is_file() and not sources_list.is_symlink():
        if any(line.strip().startswith(("deb ", "deb-src "))
               for line in sources_list.read_text(encoding="utf-8").splitlines()):
            return False
    if sources_dir.is_dir():
        for source_file in sorted((*sources_dir.glob("*.list"), *sources_dir.glob("*.sources"))):
            if source_file.is_symlink() or not source_file.is_file():
                continue
            content = source_file.read_text(encoding="utf-8")
            if source_file.suffix == ".list":
                active = any(line.strip().startswith(("deb ", "deb-src "))
                             for line in content.splitlines())
            else:
                active = bool(re.search(r"(?m)^Types:\s*(?:[^#\n]*\bdeb\b)", content))
            if active:
                return False
    os_release = root / "etc/os-release"
    if os_release.is_symlink() or not os_release.is_file():
        raise RuntimeError("Cannot configure Debian repositories: target /etc/os-release is unavailable")
    values = {}
    for line in os_release.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.partition("=")
        if separator:
            values[key] = value.strip().strip('"').strip("'")
    codename = values.get("VERSION_CODENAME", "")
    if values.get("ID") != "debian" or not re.fullmatch(r"[a-z]+", codename):
        raise RuntimeError("Automatic repository setup is supported only on Debian releases with VERSION_CODENAME")
    sources_dir.mkdir(parents=True, exist_ok=True)
    source_file = sources_dir / "smbkdv-debian.sources"
    if source_file.exists() or source_file.is_symlink():
        raise RuntimeError("Refusing to overwrite existing SMBKDV Debian source configuration")
    source_file.write_text(
        "Types: deb\n"
        "URIs: http://deb.debian.org/debian\n"
        f"Suites: {codename} {codename}-updates\n"
        "Components: main contrib non-free non-free-firmware\n"
        "Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg\n\n"
        "Types: deb\n"
        "URIs: http://security.debian.org/debian-security\n"
        f"Suites: {codename}-security\n"
        "Components: main contrib non-free non-free-firmware\n"
        "Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg\n",
        encoding="utf-8",
    )
    os.chmod(source_file, 0o644)
    return True


def _replace_source_once(source: str, old: str, new: str, label: str) -> str:
    count = source.count(old)
    if count != 1:
        raise RuntimeError(f"SMB Manager frontend patch {label}: expected one match, found {count}")
    return source.replace(old, new, 1)


def _patch_smb_frontend(frontend: Path) -> None:
    main_path = frontend / "src" / "main.jsx"
    css_path = frontend / "src" / "style.css"

    if not main_path.is_file() or not css_path.is_file():
        raise RuntimeError("SMB Manager frontend source files are missing")

    def patch_api(text: str, label: str) -> str:
        old = "const API = '/api';"
        new = "const API = '/smb-manager/api';"
        old_count = text.count(old)
        new_count = text.count(new)

        if old_count == 1 and new_count == 0:
            return text.replace(old, new, 1)
        if old_count == 0 and new_count == 1:
            return text
        raise RuntimeError(
            f"SMB Manager frontend patch {label}: "
            f"expected one original or one patched API declaration "
            f"(original={old_count}, patched={new_count})"
        )

    main = main_path.read_text(encoding="utf-8")
    main = patch_api(main, "main API proxy")

    login_old = "      await api('/info');\n\n      onLogin();"
    login_new = (
        "      await api('/info');\n"
        "      window.dispatchEvent(new Event('smbkdv:auth-changed'));\n\n"
        "      onLogin();"
    )

    if "window.dispatchEvent(new Event('smbkdv:auth-changed'));" not in main:
        main = _replace_source_once(
            main, login_old, login_new, "login synchronization"
        )

    if "localStorage.getItem('smb_token')" not in main:
        raise RuntimeError("SMB Manager token storage is not compatible with dashboard SSO")

    if "window.addEventListener('smbkdv:navigate', navigate);" not in main:
        raise RuntimeError("SMB Manager navigation event handler is missing")

    if "window.__SMBKDV_REACT_ROOT__ || document.getElementById('root')" not in main:
        raise RuntimeError("SMB Manager Shadow DOM React root support is missing")

    if "window.addEventListener('smbkdv:logout', syncAuthentication);" not in main:
        raise RuntimeError("SMB Manager logout synchronization is missing")

    main_path.write_text(main, encoding="utf-8")

    for component in ("FileManager.jsx", "StoragePage.jsx", "DiskPage.jsx"):
        component_path = frontend / "src" / component
        if not component_path.is_file():
            raise RuntimeError(
                f"SMB Manager frontend component is missing: {component}"
            )

        component_source = component_path.read_text(encoding="utf-8")
        component_source = patch_api(component_source, f"{component} API proxy")

        # Embedded components use the dashboard session token.
        # Keep this replacement idempotent for repeated installer runs.
        component_source = component_source.replace(
            "localStorage.getItem('smb_token')",
            "sessionStorage.getItem('smbkdv-token')",
        ).replace(
            'localStorage.getItem("smb_token")',
            "sessionStorage.getItem('smbkdv-token')",
        )

        if "sessionStorage.getItem('smbkdv-token')" not in component_source:
            raise RuntimeError(
                f"{component} does not use the shared dashboard token"
            )

        if "localStorage.getItem" in component_source:
            raise RuntimeError(
                f"{component} still contains direct localStorage token access"
            )

        component_path.write_text(component_source, encoding="utf-8")

    for page_css in ("StoragePage.css", "DiskPage.css"):
        page_css_path = frontend / "src" / page_css
        if not page_css_path.is_file():
            raise RuntimeError(
                f"SMB Manager stylesheet is missing: {page_css}"
            )

        page_css_path.write_text(
            page_css_path.read_text(encoding="utf-8").replace(
                "body.dark", ".dark"
            ),
            encoding="utf-8",
        )

    css = css_path.read_text(encoding="utf-8")
    if ":root{" in css:
        css = _replace_source_once(
            css, ":root{", ":host{", "Shadow DOM root selector"
        )
    elif ":host{" not in css:
        raise RuntimeError("SMB Manager CSS root selector is missing")

    css = css.replace("body.dark", ".dark")

    integration_css = """

/* SMBKDV OS unified dashboard integration */
.app > .sidebar{display:none!important}
.app{min-height:0!important;width:100%;display:block!important}
.app > main{width:100%;min-width:0;margin:0;padding:0}
.app > main > header{display:none!important}
.app .content{max-width:none;width:100%;padding:0 20px 20px}
@media(max-width:720px){
  .app{width:100%;max-width:100%;overflow-x:hidden}
  .app > main{padding:0!important;min-width:0!important}
  .app .content{padding:0 8px 16px!important;min-width:0}
  .app button,.app input,.app select,.app textarea{min-height:42px;max-width:100%;font-size:14px}
  .app input,.app select,.app textarea{width:100%;min-width:0}
  .app form{display:grid!important;grid-template-columns:minmax(0,1fr)!important;align-items:stretch!important}
  .app table{min-width:560px;font-size:12px}
  .app th,.app td{padding:8px 6px;overflow-wrap:anywhere}
  .app .content > *{max-width:100%}
  .app .diskActions{display:grid;grid-template-columns:minmax(0,1fr);gap:8px}
  .app .diskActions button{width:100%;justify-content:center;white-space:normal}
  .app .card,.app [class*="Card"]{min-width:0;max-width:100%}
}
"""

    if "SMBKDV OS unified dashboard integration" not in css:
        css += integration_css

    css_path.write_text(css, encoding="utf-8")

def _resolve_frontend_assets(dist: Path, dashboard: Path) -> None:
    index = dist / "index.html"
    assets = dist / "assets"
    if not index.is_file() or not assets.is_dir():
        raise RuntimeError("SMB Manager frontend build is missing index.html or assets/")
    markup = index.read_text(encoding="utf-8")
    js_matches = re.findall(r"<script[^>]+src=['\"]([^'\"]+\.js)['\"]", markup)
    css_matches = re.findall(r"<link[^>]+href=['\"]([^'\"]+\.css)['\"]", markup)
    if len(js_matches) != 1 or len(css_matches) != 1:
        raise RuntimeError("SMB Manager build must expose exactly one JS bundle and one CSS bundle")
    js_name = Path(js_matches[0]).name
    css_name = Path(css_matches[0]).name
    if not (assets / js_name).is_file() or not (assets / css_name).is_file():
        raise RuntimeError("SMB Manager generated asset references do not exist")
    dashboard_index = dashboard / "index.html"
    page = dashboard_index.read_text(encoding="utf-8")
    page = _replace_source_once(page, "__SMB_MANAGER_JS_ASSET__", js_name, "JS asset placeholder")
    page = _replace_source_once(page, "__SMB_MANAGER_CSS_ASSET__", css_name, "CSS asset placeholder")
    dashboard_index.write_text(page, encoding="utf-8")
    _copy_tree(assets, dashboard / "smb-manager-ui" / "assets")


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
    frontend_archive = provisioning / "smb-manager-frontend.tar.gz"
    web_source = provisioning / "web"
    dashboard_unit = provisioning / "smbkdv-dashboard.service"
    updater_source = provisioning / "updater"
    updater_unit = provisioning / "smbkdv-updater.service"
    updater_helper = updater_source / "self_update_helper.py"
    updater_recovery_unit = provisioning / "smbkdv-updater-recovery.service"
    updater_self_update_unit = provisioning / "smbkdv-updater-self-update.service"
    updater_files = ("__init__.py", "updater.py", "apply.py", "daemon.py")
    ota_public_key = provisioning / "ota-public.pem"
    version_source = provisioning / "version"
    network_agent_source = provisioning / "network-agent" / "agent.py"
    network_agent_unit = provisioning / "smb-network-agent.service"
    network_config_source = provisioning / "network-config-agent"
    network_config_units = {
        name: provisioning / name
        for name in (
            "smb-network-config-agent.service",
            "smb-network-config-rollback.service",
            "smb-network-config-rollback.timer",
        )
    }
    offline = provisioning / "offline"
    debian_repo = offline / "debian"
    wheelhouse = offline / "python"
    if (not archive.is_file() or not frontend_archive.is_file()
            or not web_source.joinpath("server.py").is_file() or not dashboard_unit.is_file()
            or not updater_unit.is_file()
            or not updater_recovery_unit.is_file()
            or not updater_self_update_unit.is_file()
            or not updater_helper.is_file()
            or not updater_source.is_dir()
            or not all((updater_source / name).is_file() for name in updater_files)
            or not network_agent_source.is_file() or not network_agent_unit.is_file()
            or not all((network_config_source / name).is_file()
                       for name in ("agent.py", "config.py", "transaction.py", "rollback.py"))
            or not all(path.is_file() for path in network_config_units.values())
            or not (debian_repo / "Packages.gz").is_file()
            or not wheelhouse.is_dir() or not any(wheelhouse.glob("*.whl"))):
        raise RuntimeError("native SMB Manager provisioning or offline payload is incomplete")

    if version_source.is_symlink() or not version_source.is_file():
        raise RuntimeError("SMBKDV version payload must be a regular file")

    try:
        version_text = version_source.read_text(
            encoding="utf-8", errors="strict"
        ).strip()
    except (OSError, UnicodeError) as exc:
        raise RuntimeError("Unable to read SMBKDV version payload") from exc

    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version_text):
        raise RuntimeError("SMBKDV version payload has an invalid version")

    if ota_public_key.is_symlink():
        raise RuntimeError("OTA public key must not be a symbolic link")
    if not ota_public_key.is_file():
        raise RuntimeError("OTA public key is required and must be a regular file")
    try:
        key_check = subprocess.run(
            ["openssl", "pkey", "-pubin", "-in", str(ota_public_key),
             "-text_pub", "-noout"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("Unable to validate OTA public key") from exc
    if key_check.returncode != 0 or "ED25519 Public-Key:" not in key_check.stdout:
        raise RuntimeError("OTA public key must be a valid Ed25519 PEM public key")

    report(42, "Установка пакетов Samba и Python")
    env = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
    target_offline = root / "opt/smbkdv-installer/provisioning/offline"
    target_wheels = target_offline / "python"
    target_offline.mkdir(parents=True, exist_ok=True)
    shutil.copytree(wheelhouse, target_wheels, dirs_exist_ok=True)
    apt_options = [
        "-o", "Dir::Etc::sourcelist=/opt/smbkdv-installer/provisioning/offline/sources.list",
        "-o", "Dir::Etc::sourceparts=-",
    ]
    _run(run, ["chroot", str(root), "apt-get", *apt_options, "update"], env=env)
    _run(run, [
        "chroot", str(root), "apt-get", *apt_options, "install", "-y", "--no-install-recommends",
        "acl", "ca-certificates", "curl", "gdisk", "e2fsprogs", "iproute2",
        "parted", "python3", "python3-venv", "samba",
        "samba-common-bin", "smbclient", "util-linux", "openssl",
        "libcrypt1", "nano",
    ], env=env)
    _ensure_debian_apt_sources(root)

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
        report(60, "Установка готового веб-интерфейса SMB Manager")
        frontend_dist = Path(temp_name) / "frontend-dist"
        frontend_dist.mkdir(parents=True, exist_ok=True)
        _run(run, [
            "tar", "-xzf", str(frontend_archive),
            "--no-same-owner", "-C", str(frontend_dist),
        ])

        if not (frontend_dist / "index.html").is_file():
            raise RuntimeError("Prebuilt SMB Manager frontend archive has no index.html")
        if not (frontend_dist / "assets").is_dir():
            raise RuntimeError("Prebuilt SMB Manager frontend archive has no assets/")

        app = root / "opt/smb-manager"
        _copy_tree(frontend_dist, app / "frontend")
        dashboard_dist = root / "tmp/smbkdv-dashboard-dist"
        _copy_tree(frontend_dist, dashboard_dist)

        report(70, "Установка Python-зависимостей SMB Manager")
        _run(run, ["chroot", str(root), "python3", "-m", "venv", "/opt/smb-manager/venv"])
        _run(run, ["chroot", str(root), "/opt/smb-manager/venv/bin/pip",
                   "install", "--no-index",
                   "--find-links=/opt/smbkdv-installer/provisioning/offline/python",
                   "--disable-pip-version-check", "--no-cache-dir",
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

        network_agent_dir = root / "opt/smb-network-agent"
        network_agent_dir.mkdir(parents=True, exist_ok=True)
        network_agent_target = network_agent_dir / "agent.py"
        shutil.copy2(network_agent_source, network_agent_target)
        network_agent_target.chmod(0o755)
        shutil.copy2(
            network_agent_unit,
            root / "etc/systemd/system/smb-network-agent.service",
        )

        network_config_target = root / "opt/smb-network-config-agent"
        network_config_target.mkdir(parents=True, exist_ok=True)
        for name in ("agent.py", "config.py", "transaction.py", "rollback.py"):
            target = network_config_target / name
            shutil.copy2(network_config_source / name, target)
            if name in {"agent.py", "rollback.py"}:
                target.chmod(0o755)

        for name, source_unit in network_config_units.items():
            shutil.copy2(source_unit, root / "etc/systemd/system" / name)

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
    _resolve_frontend_assets(root / "tmp/smbkdv-dashboard-dist", dashboard)
    shutil.rmtree(root / "tmp/smbkdv-dashboard-dist", ignore_errors=True)
    shutil.copy2(dashboard_unit, root / "etc/systemd/system/smbkdv-dashboard.service")
    (dashboard / "server.py").chmod(0o755)

    report(89, "Установка безопасной службы обновлений")
    updater_target = root / "opt/smbkdv-updater/updater"
    updater_target.mkdir(parents=True, exist_ok=True)
    for name in updater_files:
        shutil.copy2(updater_source / name, updater_target / name)
        (updater_target / name).chmod(0o644)
    shutil.copy2(updater_unit, root / "etc/systemd/system/smbkdv-updater.service")
    systemd_target = root / "etc/systemd/system"
    shutil.copy2(updater_recovery_unit, systemd_target / "smbkdv-updater-recovery.service")
    shutil.copy2(updater_self_update_unit, systemd_target / "smbkdv-updater-self-update.service")
    helper_target = root / "usr/libexec/smbkdv-updater-helper"
    helper_target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(updater_helper, helper_target)
    helper_target.chmod(0o755)

    version_target = root / "etc/smbkdv/version"
    version_target.parent.mkdir(parents=True, exist_ok=True)
    version_target.write_text(version_text + "\n", encoding="utf-8")
    version_target.chmod(0o644)

    ota_key_target = root / "etc/smbkdv/ota-public.pem"
    ota_key_target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ota_public_key, ota_key_target)
    ota_key_target.chmod(0o644)

    # Allow SSH password login for the installer-created user, never root.
    ssh_config = root / "etc/ssh/sshd_config.d/20-smbkdv-password-auth.conf"
    ssh_config.parent.mkdir(parents=True, exist_ok=True)
    ssh_config.write_text(
        "PasswordAuthentication yes\n"
        "KbdInteractiveAuthentication no\n"
        "PermitRootLogin no\n",
        encoding="utf-8",
    )

    report(91, "Включение системных служб")
    _run(run, ["systemctl", f"--root={root}", "enable",
               "ssh.service", "systemd-networkd.service", "systemd-resolved.service",
               "smb-disk-mount-root.service", "smb-disk-agent.service",
               "smb-manager-prepare.service", "smbd.service", "nmbd.service",
               "smb-manager.service", "smbkdv-updater-recovery.service",
               "smbkdv-updater.service", "smbkdv-dashboard.service",
               "smb-network-agent.service",
               "smb-network-config-agent.service",
               "smb-network-config-rollback.timer"])
    report(96, "Проверка установленной конфигурации")
    # Keep the generated token private and do not print it to installer logs.
    if env_file.stat().st_mode & 0o077:
        raise RuntimeError("administrator environment file permissions are too broad")
    report(98, "Службы SMBKDV OS установлены и готовы к первому запуску")
