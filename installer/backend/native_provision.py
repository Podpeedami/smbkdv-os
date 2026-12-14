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

SMB_MANAGER_REF = "97f584d3511d5943fbf0120cac80a83daf3f05c2"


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

    main = main_path.read_text(encoding="utf-8")
    main = _replace_source_once(main, "const API = '/api';", "const API = '/smb-manager/api';", "API proxy")
    main = main.replace("localStorage.getItem('smb_token')", "sessionStorage.getItem('smbkdv-token')")
    main = main.replace("localStorage.setItem('smb_token'", "sessionStorage.setItem('smbkdv-token'")
    main = main.replace("localStorage.removeItem('smb_token')", "sessionStorage.removeItem('smbkdv-token')")
    if "localStorage.getItem('smb_token')" in main or "localStorage.setItem('smb_token'" in main or "localStorage.removeItem('smb_token')" in main:
        raise RuntimeError("SMB Manager frontend still contains an independent token store")

    main = _replace_source_once(
        main,
        "      await api('/info');\n\n      onLogin();",
        "      await api('/info');\n      window.dispatchEvent(new Event('smbkdv:auth-changed'));\n      onLogin();",
        "login synchronization",
    )
    main = _replace_source_once(
        main,
        "  useEffect(() => {\n    document.body.className = dark ? 'dark' : '';\n    localStorage.setItem('dark', dark ? '1' : '0');\n  }, [dark]);",
        """  useEffect(() => {
    window.__SMBKDV_REACT_ROOT__?.classList.toggle('dark', dark);
    localStorage.setItem('dark', dark ? '1' : '0');
  }, [dark]);

  useEffect(() => {
    const allowed = new Set(['dashboard', 'users', 'groups', 'shares', 'files', 'storages', 'disks']);
    const navigate = (page) => setPage(allowed.has(page) ? page : 'dashboard');
    window.__SMBKDV_NAVIGATE__ = navigate;
    const pending = window.__SMBKDV_PENDING_PAGE__;
    if (pending) {
      navigate(pending);
      window.__SMBKDV_PENDING_PAGE__ = null;
    }
    return () => {
      if (window.__SMBKDV_NAVIGATE__ === navigate) delete window.__SMBKDV_NAVIGATE__;
    };
  }, []);""",
        "Shadow DOM theme and navigation",
    )
    main = _replace_source_once(
        main,
        "  const [authenticated, setAuthenticated] =\n    useState(Boolean(getToken()));",
        """  const [authenticated, setAuthenticated] =
    useState(Boolean(getToken()));

  useEffect(() => {
    const syncAuth = () => setAuthenticated(Boolean(getToken()));
    window.addEventListener('smbkdv:auth-changed', syncAuth);
    return () => window.removeEventListener('smbkdv:auth-changed', syncAuth);
  }, []);""",
        "shared authentication state",
    )
    main = _replace_source_once(
        main,
        "  function logout() {\n    sessionStorage.removeItem('smbkdv-token');\n    setAuthenticated(false);\n  }",
        """  function logout() {
    sessionStorage.removeItem('smbkdv-token');
    window.dispatchEvent(new Event('smbkdv:logout'));
    setAuthenticated(false);
  }""",
        "logout synchronization",
    )
    main = _replace_source_once(
        main,
        "createRoot(\n  document.getElementById('root')\n).render(<Root />);",
        "createRoot(window.__SMBKDV_REACT_ROOT__).render(<Root />);",
        "React root mount",
    )
    main_path.write_text(main, encoding="utf-8")

    for component in ("FileManager.jsx", "StoragePage.jsx", "DiskPage.jsx"):
        component_path = frontend / "src" / component
        if not component_path.is_file():
            raise RuntimeError(f"SMB Manager frontend component is missing: {component}")
        component_source = component_path.read_text(encoding="utf-8")
        component_source = _replace_source_once(
            component_source, "const API = '/api';", "const API = '/smb-manager/api';",
            f"{component} API proxy",
        )
        component_source = component_source.replace(
            "localStorage.getItem('smb_token')", "sessionStorage.getItem('smbkdv-token')"
        ).replace(
            'localStorage.getItem("smb_token")', 'sessionStorage.getItem("smbkdv-token")'
        )
        if "localStorage.getItem('smb_token')" in component_source or 'localStorage.getItem("smb_token")' in component_source:
            raise RuntimeError(f"{component} still reads an independent token store")
        component_path.write_text(component_source, encoding="utf-8")

    for page_css in ("StoragePage.css", "DiskPage.css"):
        page_css_path = frontend / "src" / page_css
        if not page_css_path.is_file():
            raise RuntimeError(f"SMB Manager stylesheet is missing: {page_css}")
        page_css_path.write_text(
            page_css_path.read_text(encoding="utf-8").replace("body.dark", ".dark"),
            encoding="utf-8",
        )

    css = css_path.read_text(encoding="utf-8")
    css = _replace_source_once(css, ":root{", ":host{", "Shadow DOM root selector")
    css = css.replace("body.dark", ".dark")
    css += """

/* SMBKDV OS unified dashboard integration: keep only SMB content in Shadow DOM. */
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
        "docker.io", "docker-cli", "docker-compose", "libcrypt1",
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
        _patch_smb_frontend(frontend)
        target_frontend = root / "tmp/smbkdv-frontend"
        _copy_tree(frontend, target_frontend)
        # Validate the target's Node runtime before invoking npm. A SIGTRAP here
        # is otherwise reported by /bin/sh only as exit status 133.
        _run(run, ["chroot", str(root), "node", "--version"], env=env)
        _run(run, ["chroot", str(root), "npm", "--version"], env=env)
        _run(run, ["chroot", str(root), "node", "-e",
                   "console.log('Node runtime OK:', process.version, process.arch, process.platform)"], env=env)
        # Run npm as separate commands so a failing install/build retains its own
        # stdout/stderr and the installer can display the actual failure.
        _run(run, ["chroot", str(root), "npm", "--prefix", "/tmp/smbkdv-frontend",
                   "install", "--no-audit", "--no-fund", "--foreground-scripts",
                   "--loglevel", "verbose"], env=env)
        _run(run, ["chroot", str(root), "npm", "--prefix", "/tmp/smbkdv-frontend",
                   "run", "build", "--", "--base=/smb-manager/"], env=env)
        dist = root / "tmp/smbkdv-frontend/dist"
        if not dist.is_dir():
            raise RuntimeError("SMB Manager frontend build did not create dist/")
        _copy_tree(dist, app / "frontend")
        _copy_tree(dist, root / "tmp/smbkdv-dashboard-dist")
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
    _resolve_frontend_assets(root / "tmp/smbkdv-dashboard-dist", dashboard)
    shutil.rmtree(root / "tmp/smbkdv-dashboard-dist", ignore_errors=True)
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
