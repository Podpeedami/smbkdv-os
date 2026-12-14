import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from native_provision import install_native_stack


class NativeProvisionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.root = self.base / "target"
        self.root.mkdir()
        (self.root / "etc/systemd/system").mkdir(parents=True)
        self.provisioning = self.base / "provisioning"
        self.provisioning.mkdir()
        self.web = self.provisioning / "web"
        self.web.mkdir()
        (self.web / "server.py").write_text("# dashboard\n")
        (self.web / "index.html").write_text("<html>__SMB_MANAGER_JS_ASSET__ __SMB_MANAGER_CSS_ASSET__</html>\n")
        (self.provisioning / "smbkdv-dashboard.service").write_text("[Service]\nExecStart=/usr/bin/python3 /opt/smbkdv-dashboard/server.py --port 80\n")

        source = self.base / "source"
        for path, data in {
            "backend/requirements.txt": "fastapi==0.1\n",
            "scripts/prepare-host.py": "#!/usr/bin/env python3\n",
            "disk-agent/agent.py": "#!/usr/bin/env python3\n",
            "disk-agent/smb-disk-agent.service": "[Service]\n",
            "disk-agent/smb-disk-mount-root.service": "[Service]\n",
            "systemd/smb-manager-prepare.service": "[Service]\n",
            "systemd/smb-manager.service": "[Service]\nExecStart=/opt/smb-manager/venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8082\n",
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
}
function Root() {
  const [authenticated, setAuthenticated] =
    useState(Boolean(getToken()));
  function logout() {
    localStorage.removeItem('smb_token');
    setAuthenticated(false);
  }
}
createRoot(
  document.getElementById('root')
).render(<Root />);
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

    def tearDown(self):
        self.temp.cleanup()

    def test_installs_native_stack_and_keeps_admin_password_hash(self):
        calls = []
        def run(argv, **kwargs):
            calls.append(list(argv))
            if argv[0] == "tar":
                return subprocess.run(argv, **kwargs)
            if argv[0] == "chroot" and len(argv) > 2 and argv[2] == "npm" and "run" in argv:
                dist = self.root / "tmp/smbkdv-frontend/dist"
                dist.mkdir(parents=True, exist_ok=True)
                assets = dist / "assets"
                assets.mkdir(parents=True, exist_ok=True)
                (assets / "index-test.js").write_text("compiled js")
                (assets / "index-test.css").write_text("compiled css")
                (dist / "index.html").write_text('<script type="module" src="/smb-manager/assets/index-test.js"></script><link rel="stylesheet" href="/smb-manager/assets/index-test.css">')
                self.patched_main = (self.root / "tmp/smbkdv-frontend/src/main.jsx").read_text()
                self.patched_css = (self.root / "tmp/smbkdv-frontend/src/style.css").read_text()
                self.patched_components = {
                    name: (self.root / "tmp/smbkdv-frontend/src" / name).read_text()
                    for name in ("FileManager.jsx", "StoragePage.jsx", "DiskPage.jsx")
                }
                self.patched_page_css = {
                    name: (self.root / "tmp/smbkdv-frontend/src" / name).read_text()
                    for name in ("StoragePage.css", "DiskPage.css")
                }
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        events = []
        password_hash = "$6$rounds=5000$salt$" + "a" * 86
        install_native_stack(
            self.root, self.provisioning, "admin", password_hash,
            run=run, progress=lambda percent, message: events.append(percent),
        )

        docker_install = next(call for call in calls if call[:3] == ["chroot", str(self.root), "apt-get"] and "install" in call)
        self.assertIn("docker.io", docker_install)
        self.assertIn("docker-cli", docker_install)

        env_file = self.root / "opt/smbkdv/.env"
        env = env_file.read_text()
        self.assertIn("ADMIN_USER=admin\n", env)
        self.assertIn(f"ADMIN_PASSWORD_HASH={password_hash}\n", env)
        token = next(line.split("=", 1)[1] for line in env.splitlines() if line.startswith("ADMIN_TOKEN="))
        self.assertEqual(len(token), 64)
        self.assertEqual(env_file.stat().st_mode & 0o777, 0o600)
        self.assertTrue((self.root / "opt/smb-manager/frontend/index.html").is_file())
        dashboard = self.root / "opt/smbkdv-dashboard"
        dashboard_html = (dashboard / "index.html").read_text()
        self.assertIn("index-test.js", dashboard_html)
        self.assertIn("index-test.css", dashboard_html)
        dashboard_source = Path(__file__).parents[2] / "web" / "index.html"
        dashboard_source_html = dashboard_source.read_text(encoding="utf-8")
        self.assertIn("@media(max-width:680px)", dashboard_source_html)
        self.assertIn(".nav button{flex:0 0 auto", dashboard_source_html)
        self.assertTrue((dashboard / "smb-manager-ui/assets/index-test.js").is_file())
        self.assertIn("smbkdv-token", self.patched_main)
        self.assertIn("/smb-manager/api", self.patched_main)
        self.assertIn("__SMBKDV_NAVIGATE__", self.patched_main)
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
        manager_unit = (self.root / "etc/systemd/system/smb-manager.service").read_text()
        self.assertIn("--host 127.0.0.1 --port 8082", manager_unit)
        self.assertTrue(any("smb-manager.service" in call for call in calls))
        self.assertIn(98, events)

    def test_installer_completion_offers_reboot_after_success(self):
        installer = Path(__file__).parents[1] / "gui" / "main.py"
        source = installer.read_text(encoding="utf-8")
        self.assertIn('result_dialog.add_button("Перезагрузить", Gtk.ResponseType.ACCEPT)', source)
        self.assertIn('subprocess.run(["systemctl", "reboot"], check=True, timeout=10)', source)
        self.assertIn('result_dialog.set_default_response(Gtk.ResponseType.ACCEPT)', source)


if __name__ == "__main__":
    unittest.main()
