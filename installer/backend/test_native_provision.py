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
        (self.web / "index.html").write_text("<html></html>\n")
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
            if argv[0] == "chroot" and "/bin/sh" in argv:
                dist = self.root / "tmp/smbkdv-frontend/dist"
                dist.mkdir(parents=True, exist_ok=True)
                (dist / "index.html").write_text("built frontend")
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        events = []
        password_hash = "$6$rounds=5000$salt$" + "a" * 86
        install_native_stack(
            self.root, self.provisioning, "admin", password_hash,
            run=run, progress=lambda percent, message: events.append(percent),
        )

        env_file = self.root / "opt/smbkdv/.env"
        env = env_file.read_text()
        self.assertIn("ADMIN_USER=admin\n", env)
        self.assertIn(f"ADMIN_PASSWORD_HASH={password_hash}\n", env)
        token = next(line.split("=", 1)[1] for line in env.splitlines() if line.startswith("ADMIN_TOKEN="))
        self.assertEqual(len(token), 64)
        self.assertEqual(env_file.stat().st_mode & 0o777, 0o600)
        self.assertTrue((self.root / "opt/smb-manager/frontend/index.html").is_file())
        self.assertTrue((self.root / "opt/smb-disk-agent/agent.py").is_file())
        manager_unit = (self.root / "etc/systemd/system/smb-manager.service").read_text()
        self.assertIn("--host 127.0.0.1 --port 8082", manager_unit)
        self.assertTrue(any("smb-manager.service" in call for call in calls))
        self.assertIn(98, events)


if __name__ == "__main__":
    unittest.main()
