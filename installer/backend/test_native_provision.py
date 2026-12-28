import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from native_provision import _ensure_debian_apt_sources, _patch_smb_frontend, install_native_stack


class DebianAptSourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "etc").mkdir()
        (self.root / "etc/os-release").write_text(
            "ID=debian" + chr(10) + "VERSION_CODENAME=trixie" + chr(10), encoding="utf-8"
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_creates_official_sources_when_target_has_none(self):
        self.assertTrue(_ensure_debian_apt_sources(self.root))
        sources = self.root / "etc/apt/sources.list.d/smbkdv-debian.sources"
        content = sources.read_text(encoding="utf-8")
        self.assertIn("Suites: trixie trixie-updates", content)
        self.assertIn("Suites: trixie-security", content)
        self.assertIn("Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg", content)
        self.assertEqual(sources.stat().st_mode & 0o777, 0o644)

    def test_preserves_existing_active_sources(self):
        sources_list = self.root / "etc/apt/sources.list"
        sources_list.parent.mkdir(parents=True)
        sources_list.write_text("deb https://mirror.example/debian trixie main" + chr(10))
        self.assertFalse(_ensure_debian_apt_sources(self.root))
        self.assertFalse((self.root / "etc/apt/sources.list.d/smbkdv-debian.sources").exists())

    def test_rejects_non_debian_target(self):
        (self.root / "etc/os-release").write_text(
            "ID=ubuntu" + chr(10) + "VERSION_CODENAME=noble" + chr(10), encoding="utf-8"
        )
        with self.assertRaises(RuntimeError):
            _ensure_debian_apt_sources(self.root)


class NativeProvisionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.root = self.base / "target"
        self.root.mkdir()
        (self.root / "etc/systemd/system").mkdir(parents=True)
        (self.root / "etc/os-release").write_text(
            'ID=debian\nVERSION_CODENAME=trixie\n', encoding="utf-8"
        )
        self.provisioning = self.base / "provisioning"
        self.provisioning.mkdir()
        (self.provisioning / "version").write_text("0.1.0\n", encoding="utf-8")
        private_key = self.base / "ota-test-private.pem"
        public_key = self.provisioning / "ota-public.pem"
        subprocess.run(
            ["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(private_key)],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        subprocess.run(
            ["openssl", "pkey", "-in", str(private_key), "-pubout", "-out", str(public_key)],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.web = self.provisioning / "web"
        self.web.mkdir()
        (self.web / "server.py").write_text("# dashboard\n")
        (self.web / "index.html").write_text("<html>__SMB_MANAGER_JS_ASSET__ __SMB_MANAGER_CSS_ASSET__</html>\n")
        (self.provisioning / "smbkdv-dashboard.service").write_text("[Service]\nExecStart=/usr/bin/python3 /opt/smbkdv-dashboard/server.py --port 80\n")

        updater_source = self.provisioning / "updater"
        updater_source.mkdir()
        repo_updater = Path(__file__).parents[2] / "updater"
        for name in ("__init__.py", "updater.py", "apply.py", "daemon.py", "self_update_helper.py"):
            shutil.copy2(repo_updater / name, updater_source / name)
        systemd_source = Path(__file__).parents[2] / "systemd"
        for name in (
            "smbkdv-updater.service",
            "smbkdv-updater-recovery.service",
            "smbkdv-updater-self-update.service",
        ):
            shutil.copy2(systemd_source / name, self.provisioning / name)

        network_agent_dir = self.provisioning / "network-agent"
        network_agent_dir.mkdir()
        (network_agent_dir / "agent.py").write_text("#!/usr/bin/env python3\n")
        (self.provisioning / "smb-network-agent.service").write_text(
            "[Service]\nExecStart=/usr/bin/python3 /opt/smb-network-agent/agent.py\n"
        )

        config_agent_dir = self.provisioning / "network-config-agent"
        config_agent_dir.mkdir()
        for name in ("agent.py", "config.py", "transaction.py", "rollback.py"):
            (config_agent_dir / name).write_text("#!/usr/bin/env python3\n")

        systemd_dir = Path(__file__).parents[2] / "systemd"
        for name in (
            "smb-network-config-agent.service",
            "smb-network-config-rollback.service",
            "smb-network-config-rollback.timer",
        ):
            shutil.copy2(systemd_dir / name, self.provisioning / name)

        offline = self.provisioning / "offline"
        repo = offline / "debian"
        repo.mkdir(parents=True)
        (repo / "Packages.gz").write_bytes(b"test package index")
        (repo / "Release").write_text("Origin: Debian\n")
        (repo / "fixture.deb").write_bytes(b"test package")
        wheelhouse = offline / "python"
        wheelhouse.mkdir()
        (wheelhouse / "fixture-1.0-py3-none-any.whl").write_bytes(b"test wheel")

        source = self.base / "source"
        for path, data in {
            "backend/requirements.txt": "fastapi==0.1\n",
            "backend/app/main.py": (
                'import os\nfrom pathlib import Path\n'
                'FRONTEND_DIR = Path(os.getenv("FRONTEND_DIR", "/app/frontend"))\n'
            ),
            "scripts/prepare-host.py": "#!/usr/bin/env python3\n",
            "disk-agent/agent.py": "#!/usr/bin/env python3\n",
            "disk-agent/smb-disk-agent.service": "[Service]\n",
            "disk-agent/smb-disk-mount-root.service": "[Service]\n",
            "systemd/smb-manager-prepare.service": "[Service]\n",
            "systemd/smb-manager.service": "[Service]\nEnvironment=FRONTEND_DIR=/opt/smb-manager/frontend\nExecStart=/opt/smb-manager/venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8082\n",
            "systemd/smbd.service.d/smb-manager.conf": "[Unit]\n",
            "frontend/package.json": '{"scripts":{"build":"vite build"}}\n',
            "frontend/src/main.jsx": """const API = '/api';
function getToken() { return localStorage.getItem('smb_token') || ''; }
function submit() {
      localStorage.setItem('smb_token', token.trim());
      await api('/info');

      onLogin();
}
function App() {
  useEffect(() => {
    document.body.className = dark ? 'dark' : '';
    localStorage.setItem('dark', dark ? '1' : '0');
  }, [dark]);

  useEffect(() => {
    const navigate = (event) => {
      const next = event.detail;
      if (['dashboard', 'users', 'groups', 'shares'].includes(next)) {
        setPage(next);
      }
    };
    window.addEventListener('smbkdv:navigate', navigate);
    return () => window.removeEventListener('smbkdv:navigate', navigate);
  }, []);
}
function Root() {
  const [authenticated, setAuthenticated] =
    useState(Boolean(getToken()));

  useEffect(() => {
    const syncAuthentication = () => {
      setAuthenticated(Boolean(getToken()));
    };
    window.addEventListener('smbkdv:auth-changed', syncAuthentication);
    window.addEventListener('smbkdv:logout', syncAuthentication);
    return () => {
      window.removeEventListener('smbkdv:auth-changed', syncAuthentication);
      window.removeEventListener('smbkdv:logout', syncAuthentication);
    };
  }, []);

  function logout() {
    localStorage.removeItem('smb_token');
    setAuthenticated(false);
    window.dispatchEvent(new Event('smbkdv:logout'));
  }
}
const mountNode = window.__SMBKDV_REACT_ROOT__ || document.getElementById('root');
if (!mountNode) throw new Error('SMB Manager React root not found');
createRoot(mountNode).render(<Root />);
""",
            "frontend/src/style.css": ":root{color-scheme:dark} body.dark .app{color:white}\n",
            "frontend/src/FileManager.jsx": "const API = '/api'; function token(){return localStorage.getItem('smb_token') || '';}\n",
            "frontend/src/StoragePage.jsx": "const API = '/api'; const token = localStorage.getItem('smb_token') || '';\n",
            "frontend/src/DiskPage.jsx": "const API = '/api'; const a = localStorage.getItem('smb_token') || ''; const b = localStorage.getItem(\"smb_token\") || '';\n",
            "frontend/src/StoragePage.css": "body.dark .storageCard{color:white}\n",
            "frontend/src/DiskPage.css": "body.dark .diskCard{color:white}\n",
        }.items():
            target = source / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(data)
        self.archive = self.provisioning / "smb-manager-source.tar.gz"
        with tarfile.open(self.archive, "w:gz") as archive:
            archive.add(source, arcname="smb-managerKDV-commit")

        frontend_build = self.base / "frontend-build"
        shutil.copytree(source / "frontend", frontend_build)
        _patch_smb_frontend(frontend_build)

        self.patched_main = (frontend_build / "src/main.jsx").read_text()
        self.patched_css = (frontend_build / "src/style.css").read_text()
        self.patched_components = {
            name: (frontend_build / "src" / name).read_text()
            for name in ("FileManager.jsx", "StoragePage.jsx", "DiskPage.jsx")
        }
        self.patched_page_css = {
            name: (frontend_build / "src" / name).read_text()
            for name in ("StoragePage.css", "DiskPage.css")
        }

        frontend_dist = self.base / "frontend-dist"
        assets = frontend_dist / "assets"
        assets.mkdir(parents=True)
        (frontend_dist / "index.html").write_text(
            '<script type="module" src="/smb-manager/assets/index-test.js"></script>'
            '<link rel="stylesheet" href="/smb-manager/assets/index-test.css">'
        )
        (assets / "index-test.js").write_text("compiled js")
        (assets / "index-test.css").write_text("compiled css")

        self.frontend_archive = self.provisioning / "smb-manager-frontend.tar.gz"
        with tarfile.open(self.frontend_archive, "w:gz") as archive:
            archive.add(frontend_dist / "index.html", arcname="index.html")
            archive.add(assets, arcname="assets")

    def tearDown(self):
        self.temp.cleanup()

    def test_installs_native_stack_and_keeps_admin_password_hash(self):
        calls = []
        def run(argv, **kwargs):
            calls.append(list(argv))
            if argv[0] == "tar":
                return subprocess.run(argv, **kwargs)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        events = []
        password_hash = "$6$rounds=5000$salt$" + "a" * 86
        install_native_stack(
            self.root, self.provisioning, "admin", password_hash,
            run=run, progress=lambda percent, message: events.append(percent),
        )

        installed_version = self.root / "etc/smbkdv/version"
        self.assertEqual(
            installed_version.read_text(encoding="utf-8"),
            "0.1.0\n",
        )
        self.assertEqual(
            installed_version.stat().st_mode & 0o777,
            0o644,
        )

        installed_key = self.root / "etc/smbkdv/ota-public.pem"
        self.assertTrue(installed_key.is_file())
        self.assertEqual(installed_key.stat().st_mode & 0o777, 0o644)

        package_install = next(call for call in calls if call[:3] == ["chroot", str(self.root), "apt-get"] and "install" in call)
        self.assertIn("samba", package_install)
        self.assertIn("python3-venv", package_install)
        self.assertIn("nano", package_install)
        self.assertIn(
            "Dir::Etc::sourcelist=/opt/smbkdv-installer/provisioning/offline/sources.list",
            package_install,
        )
        self.assertIn("Dir::Etc::sourceparts=-", package_install)

        pip_install = next(
            call for call in calls
            if "/opt/smb-manager/venv/bin/pip" in call and "install" in call
        )
        self.assertIn("--no-index", pip_install)
        self.assertIn(
            "--find-links=/opt/smbkdv-installer/provisioning/offline/python",
            pip_install,
        )
        self.assertTrue(
            (self.root / "opt/smbkdv-installer/provisioning/offline/python/"
             "fixture-1.0-py3-none-any.whl").is_file()
        )
        self.assertFalse(any("docker" in str(arg).lower() for call in calls for arg in call))
        enable_call = next(call for call in calls if "systemctl" in call and "enable" in call)
        self.assertFalse(any("docker" in str(arg).lower() for arg in enable_call))
        self.assertIn("systemd-networkd.service", enable_call)
        self.assertIn("systemd-resolved.service", enable_call)
        self.assertIn("smbkdv-updater.service", enable_call)
        self.assertIn("smbkdv-updater-recovery.service", enable_call)
        installed_helper = self.root / "usr/libexec/smbkdv-updater-helper"
        self.assertTrue(installed_helper.is_file())
        self.assertEqual(installed_helper.stat().st_mode & 0o777, 0o755)
        for unit_name in (
            "smbkdv-updater.service",
            "smbkdv-updater-recovery.service",
            "smbkdv-updater-self-update.service",
        ):
            self.assertTrue((self.root / "etc/systemd/system" / unit_name).is_file())
        installed_updater = self.root / "opt/smbkdv-updater/updater"
        updater_files = ("__init__.py", "updater.py", "apply.py", "daemon.py")
        repo_updater = Path(__file__).parents[2] / "updater"
        self.assertEqual(
            {path.name for path in installed_updater.iterdir()},
            set(updater_files),
        )
        for name in updater_files:
            with self.subTest(updater_file=name):
                self.assertTrue((installed_updater / name).is_file(), name)
                self.assertEqual(
                    (installed_updater / name).read_bytes(),
                    (repo_updater / name).read_bytes(),
                    f"{name} differs from repository source",
                )
        self.assertTrue(
            (self.root / "etc/systemd/system/smbkdv-updater.service").is_file()
        )
        self.assertNotIn("systemd-networkd-wait-online.service", enable_call)

        updater_unit = (
            Path(__file__).parents[2] / "systemd" / "smbkdv-updater.service"
        ).read_text(encoding="utf-8")
        self.assertIn("ProtectSystem=strict", updater_unit)
        self.assertIn("ReadWritePaths=/var/lib/smbkdv-updater", updater_unit)
        self.assertIn("/etc/smbkdv", updater_unit.split("ReadWritePaths=", 1)[1].splitlines()[0])
        self.assertIn(
            "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6",
            updater_unit,
        )
        self.assertIn("NoNewPrivileges=yes", updater_unit)
        self.assertIn("CapabilityBoundingSet=", updater_unit)
        self.assertIn("Requires=smbkdv-updater-recovery.service", updater_unit)
        recovery_unit = (
            Path(__file__).parents[2] / "systemd" / "smbkdv-updater-recovery.service"
        ).read_text(encoding="utf-8")
        self.assertIn("Before=smbkdv-updater.service", recovery_unit)
        self.assertIn("ExecStart=/usr/bin/python3 /usr/libexec/smbkdv-updater-helper recover", recovery_unit)
        self_update_unit = (
            Path(__file__).parents[2] / "systemd" / "smbkdv-updater-self-update.service"
        ).read_text(encoding="utf-8")
        self.assertIn("ExecStart=/usr/bin/python3 /usr/libexec/smbkdv-updater-helper install", self_update_unit)
        self.assertIn("ReadWritePaths=/var/lib/smbkdv-updater", self_update_unit)

        dashboard_unit = (
            Path(__file__).parents[2] / "systemd" / "smbkdv-dashboard.service"
        ).read_text(encoding="utf-8")
        self.assertNotIn("network-online.target", dashboard_unit)
        self.assertIn("After=smb-disk-agent.service smb-manager.service", dashboard_unit)
        self.assertIn("Wants=smb-manager.service", dashboard_unit)
        self.assertNotIn("smbkdv-updater.service", dashboard_unit.split("[Service]", 1)[0])


        ssh_config = self.root / "etc/ssh/sshd_config.d/20-smbkdv-password-auth.conf"
        self.assertTrue(ssh_config.is_file())
        ssh_settings = ssh_config.read_text()
        self.assertIn("PasswordAuthentication yes", ssh_settings)
        self.assertIn("KbdInteractiveAuthentication no", ssh_settings)
        self.assertIn("PermitRootLogin no", ssh_settings)
        env_file = self.root / "opt/smbkdv/.env"
        env = env_file.read_text()
        self.assertIn("ADMIN_USER=admin\n", env)
        self.assertIn(f"ADMIN_PASSWORD_HASH={password_hash}\n", env)
        token = next(line.split("=", 1)[1] for line in env.splitlines() if line.startswith("ADMIN_TOKEN="))
        self.assertEqual(len(token), 64)
        self.assertEqual(env_file.stat().st_mode & 0o777, 0o600)
        self.assertTrue((self.root / "opt/smb-manager/frontend/index.html").is_file())
        installed_backend = self.root / "opt/smb-manager/backend/app/main.py"
        self.assertTrue(installed_backend.is_file())
        backend_source = installed_backend.read_text(encoding="utf-8")
        self.assertIn(
            'FRONTEND_DIR = Path(os.getenv("FRONTEND_DIR", "/app/frontend"))',
            backend_source,
        )
        manager_unit = (
            self.root / "etc/systemd/system/smb-manager.service"
        ).read_text(encoding="utf-8")
        self.assertIn(
            "Environment=FRONTEND_DIR=/opt/smb-manager/frontend",
            manager_unit,
        )
        dashboard = self.root / "opt/smbkdv-dashboard"
        dashboard_html = (dashboard / "index.html").read_text()
        self.assertIn("index-test.js", dashboard_html)
        self.assertIn("index-test.css", dashboard_html)
        dashboard_source = Path(__file__).parents[2] / "web" / "index.html"
        dashboard_source_html = dashboard_source.read_text(encoding="utf-8")
        self.assertIn("@media(max-width:680px)", dashboard_source_html)
        self.assertIn(".nav button{flex:0 0 auto", dashboard_source_html)
        self.assertTrue((dashboard / "smb-manager-ui/assets/index-test.js").is_file())
        self.assertIn("localStorage.getItem('smb_token')", self.patched_main)
        self.assertIn("/smb-manager/api", self.patched_main)
        self.assertIn("smbkdv:navigate", self.patched_main)
        self.assertIn(":host{", self.patched_css)
        self.assertIn(".dark .app", self.patched_css)
        self.assertIn("@media(max-width:720px)", self.patched_css)
        self.assertIn(".app table{min-width:560px", self.patched_css)
        for component in self.patched_components.values():
            self.assertIn("/smb-manager/api", component)
            self.assertIn("smbkdv-token", component)
            self.assertNotIn("localStorage.getItem", component)
        for stylesheet in self.patched_page_css.values():
            self.assertIn(".dark", stylesheet)
            self.assertNotIn("body.dark", stylesheet)
        self.assertTrue((self.root / "opt/smb-disk-agent/agent.py").is_file())
        network_agent = self.root / "opt/smb-network-agent/agent.py"
        self.assertTrue(network_agent.is_file())
        self.assertEqual(network_agent.stat().st_mode & 0o777, 0o755)
        network_unit = self.root / "etc/systemd/system/smb-network-agent.service"
        self.assertTrue(network_unit.is_file())
        self.assertIn("/opt/smb-network-agent/agent.py", network_unit.read_text())
        self.assertIn("smb-network-agent.service", enable_call)

        network_config_unit = (
            self.root / "etc/systemd/system/smb-network-config-agent.service"
        )
        self.assertTrue(network_config_unit.is_file())
        source_network_config_unit = (
            Path(__file__).parents[2] / "systemd" / "smb-network-config-agent.service"
        )
        self.assertEqual(
            network_config_unit.read_text(encoding="utf-8"),
            source_network_config_unit.read_text(encoding="utf-8"),
        )
        installed_network_config = network_config_unit.read_text(encoding="utf-8")
        self.assertIn("StateDirectory=smb-network-config", installed_network_config)
        self.assertIn("StateDirectoryMode=0700", installed_network_config)
        self.assertIn("smb-network-config-agent.service", enable_call)
        manager_unit = (self.root / "etc/systemd/system/smb-manager.service").read_text()
        self.assertIn("--host 127.0.0.1 --port 8082", manager_unit)
        self.assertTrue(any("smb-manager.service" in call for call in calls))
        self.assertIn(98, events)

    def test_installs_valid_ota_public_key_with_read_only_permissions(self):
        private_key = self.base / "ota-test-private.pem"
        public_key = self.provisioning / "ota-public.pem"

        subprocess.run(
            [
                "openssl", "genpkey", "-algorithm", "ED25519",
                "-out", str(private_key),
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        subprocess.run(
            [
                "openssl", "pkey", "-in", str(private_key),
                "-pubout", "-out", str(public_key),
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        expected_public_key = public_key.read_bytes()

        def run(argv, **kwargs):
            if argv[0] == "tar":
                return subprocess.run(argv, **kwargs)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        password_hash = "$6$rounds=5000$salt$" + "a" * 86
        install_native_stack(
            self.root, self.provisioning, "admin", password_hash,
            run=run,
        )

        installed_key = self.root / "etc/smbkdv/ota-public.pem"
        self.assertTrue(installed_key.is_file())
        self.assertEqual(installed_key.read_bytes(), expected_public_key)
        self.assertEqual(installed_key.stat().st_mode & 0o777, 0o644)
        self.assertFalse(
            (self.root / "etc/smbkdv/ota-private.pem").exists()
        )

    def test_rejects_missing_version_payload(self):
        (self.provisioning / "version").unlink()

        password_hash = "$6$rounds=5000$salt$" + "a" * 86
        with self.assertRaisesRegex(RuntimeError, "version payload must be a regular file"):
            install_native_stack(
                self.root, self.provisioning, "admin", password_hash,
                run=lambda argv, **kwargs: SimpleNamespace(
                    stdout="", stderr="", returncode=0
                ),
            )

        self.assertFalse((self.root / "etc/smbkdv/version").exists())

    def test_rejects_invalid_version_payload(self):
        (self.provisioning / "version").write_text(
            "0.1.invalid\\n", encoding="utf-8"
        )

        password_hash = "$6$rounds=5000$salt$" + "a" * 86
        with self.assertRaisesRegex(RuntimeError, "version payload has an invalid version"):
            install_native_stack(
                self.root, self.provisioning, "admin", password_hash,
                run=lambda argv, **kwargs: SimpleNamespace(
                    stdout="", stderr="", returncode=0
                ),
            )

        self.assertFalse((self.root / "etc/smbkdv/version").exists())

    def test_rejects_symlink_version_payload(self):
        real_version = self.base / "real-version"
        real_version.write_text("0.1.0\\n", encoding="utf-8")
        version_source = self.provisioning / "version"
        version_source.unlink()
        version_source.symlink_to(real_version)

        password_hash = "$6$rounds=5000$salt$" + "a" * 86
        with self.assertRaisesRegex(RuntimeError, "version payload must be a regular file"):
            install_native_stack(
                self.root, self.provisioning, "admin", password_hash,
                run=lambda argv, **kwargs: SimpleNamespace(
                    stdout="", stderr="", returncode=0
                ),
            )

        self.assertFalse((self.root / "etc/smbkdv/version").exists())

    def test_rejects_missing_ota_public_key(self):
        (self.provisioning / "ota-public.pem").unlink()

        password_hash = "$6$rounds=5000$salt$" + "a" * 86
        with self.assertRaisesRegex(RuntimeError, "OTA public key is required"):
            install_native_stack(
                self.root, self.provisioning, "admin", password_hash,
                run=lambda argv, **kwargs: SimpleNamespace(
                    stdout="", stderr="", returncode=0
                ),
            )

        self.assertFalse((self.root / "etc/smbkdv/ota-public.pem").exists())

    def test_rejects_invalid_ota_public_key(self):
        public_key = self.provisioning / "ota-public.pem"
        public_key.write_text("this is not a PEM public key\\n", encoding="utf-8")

        password_hash = "$6$rounds=5000$salt$" + "a" * 86

        with self.assertRaisesRegex(RuntimeError, "valid Ed25519 PEM public key"):
            install_native_stack(
                self.root, self.provisioning, "admin", password_hash,
                run=lambda argv, **kwargs: SimpleNamespace(
                    stdout="", stderr="", returncode=0
                ),
            )

        self.assertFalse(
            (self.root / "etc/smbkdv/ota-public.pem").exists()
        )

    def test_rejects_symlink_ota_public_key(self):
        real_key = self.base / "real-ota-public.pem"
        real_key.write_text("not important for symlink rejection\\n", encoding="utf-8")

        public_key = self.provisioning / "ota-public.pem"
        # Replace the valid fixture key with the symlink under test.
        public_key.unlink()
        public_key.symlink_to(real_key)

        password_hash = "$6$rounds=5000$salt$" + "a" * 86

        with self.assertRaisesRegex(RuntimeError, "must not be a symbolic link"):
            install_native_stack(
                self.root, self.provisioning, "admin", password_hash,
                run=lambda argv, **kwargs: SimpleNamespace(
                    stdout="", stderr="", returncode=0
                ),
            )

        self.assertFalse(
            (self.root / "etc/smbkdv/ota-public.pem").exists()
        )

    def test_rejects_dangling_symlink_ota_public_key(self):
        public_key = self.provisioning / "ota-public.pem"
        public_key.unlink()
        missing_target = self.base / "missing-ota-public.pem"
        public_key.symlink_to(missing_target)

        self.assertTrue(public_key.is_symlink())
        self.assertFalse(public_key.exists())

        password_hash = "$6$rounds=5000$salt$" + "a" * 86

        with self.assertRaisesRegex(RuntimeError, "must not be a symbolic link"):
            install_native_stack(
                self.root, self.provisioning, "admin", password_hash,
                run=lambda argv, **kwargs: SimpleNamespace(
                    stdout="", stderr="", returncode=0
                ),
            )

        self.assertFalse(
            (self.root / "etc/smbkdv/ota-public.pem").exists()
        )

    def test_installer_completion_offers_reboot_after_success(self):
        installer = Path(__file__).parents[1] / "gui" / "main.py"
        source = installer.read_text(encoding="utf-8")
        self.assertIn('result_dialog.add_button("Перезагрузить", Gtk.ResponseType.ACCEPT)', source)
        self.assertIn('subprocess.run(["systemctl", "reboot"], check=True, timeout=10)', source)
        self.assertIn('result_dialog.set_default_response(Gtk.ResponseType.ACCEPT)', source)


    def test_installer_hides_static_network_fields_after_show_all(self):
        source = (
            Path(__file__).parents[1] / "gui" / "main.py"
        ).read_text(encoding="utf-8")

        start = source.index(
            '        network_mode.connect("changed", update_network_fields)'
        )
        show = source.index("        dialog.show_all()", start)
        update = source.index("        update_network_fields()", show)
        response = source.index("        response = dialog.run()", update)

        self.assertLess(show, update)
        self.assertLess(update, response)


    def test_network_config_agent_service_manages_state_directory(self):
        unit = (
            Path(__file__).parents[2]
            / "systemd"
            / "smb-network-config-agent.service"
        )
        source = unit.read_text(encoding="utf-8")

        self.assertIn("StateDirectory=smb-network-config", source)
        self.assertIn("StateDirectoryMode=0700", source)
        self.assertNotIn("/var/lib/smb-network-config", source.split("ReadWritePaths=", 1)[1].splitlines()[0])
        self.assertIn(
            "ReadWritePaths=/etc/systemd/network /run/smb-network-config-agent",
            source,
        )

    def test_network_rollback_service_retries_until_success(self):
        unit = (
            Path(__file__).parents[2]
            / "systemd"
            / "smb-network-config-rollback.service"
        )
        source = unit.read_text(encoding="utf-8")

        self.assertIn("StartLimitIntervalSec=0", source)
        self.assertIn("Type=oneshot", source)
        self.assertIn("Restart=on-failure", source)
        self.assertIn("RestartSec=15s", source)
        self.assertIn(
            "ExecStart=/usr/bin/python3 /opt/smb-network-config-agent/rollback.py",
            source,
        )

    def test_network_rollback_timer_keeps_initial_90_second_delay(self):
        unit = (
            Path(__file__).parents[2]
            / "systemd"
            / "smb-network-config-rollback.timer"
        )
        source = unit.read_text(encoding="utf-8")

        self.assertIn("OnActiveSec=90s", source)
        self.assertIn("Unit=smb-network-config-rollback.service", source)



if __name__ == "__main__":
    unittest.main()
