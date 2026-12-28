import hashlib
import io
import json
import tarfile
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import updater.daemon as daemon
from updater.apply import ApplyError

from updater.daemon import parse_request, prepare_update, install_prepared_update


class RequestParsingTests(unittest.TestCase):
    def test_accepts_status_request(self):
        self.assertEqual(
            parse_request(b'{"action":"status"}\n'),
            {"action": "status"},
        )

    def test_accepts_check_request(self):
        self.assertEqual(
            parse_request(b'{"action":"check"}\n'),
            {"action": "check"},
        )

    def test_accepts_job_status_request(self):
        job_id = "a" * 32
        self.assertEqual(
            parse_request(
                ('{"action":"job_status","job_id":"' + job_id + '"}\n').encode()
            ),
            {"action": "job_status", "job_id": job_id},
        )

    def test_rejects_invalid_job_status_id(self):
        with self.assertRaises(ValueError):
            parse_request(b'{"action":"job_status","job_id":"bad"}\n')

    def test_rejects_unknown_action(self):
        with self.assertRaises(ValueError):
            parse_request(b'{"action":"shell"}\n')

    def test_rejects_extra_fields(self):
        with self.assertRaises(ValueError):
            parse_request(b'{"action":"status","command":"id"}\n')

    def test_rejects_missing_action(self):
        with self.assertRaises(ValueError):
            parse_request(b'{}\n')

    def test_rejects_non_object_json(self):
        with self.assertRaises(ValueError):
            parse_request(b'["status"]\n')

    def test_rejects_invalid_json(self):
        with self.assertRaises(ValueError):
            parse_request(b'{invalid}\n')

    def test_rejects_invalid_utf8(self):
        with self.assertRaises(ValueError):
            parse_request(b'{"action":"status"}\xff\n')

    def test_rejects_missing_newline(self):
        with self.assertRaises(ValueError):
            parse_request(b'{"action":"status"}')

    def test_rejects_oversized_request(self):
        with self.assertRaises(ValueError):
            parse_request(b'{"action":"' + b'a' * 9000 + b'"}\n')


if __name__ == "__main__":
    unittest.main()


class ReleaseMetadataTests(unittest.TestCase):
    def test_accepts_expected_release_assets(self):
        from updater.daemon import parse_release_metadata

        release = {
            "tag_name": "v0.1.1",
            "draft": False,
            "prerelease": False,
            "assets": [
                {"name": "manifest.json", "browser_download_url": "https://github.com/Podpeedami/smbkdv-os/releases/download/v0.1.1/manifest.json"},
                {"name": "manifest.sig", "browser_download_url": "https://github.com/Podpeedami/smbkdv-os/releases/download/v0.1.1/manifest.sig"},
                {"name": "smbkdv-update.tar.gz", "browser_download_url": "https://github.com/Podpeedami/smbkdv-os/releases/download/v0.1.1/smbkdv-update.tar.gz"},
            ],
        }
        result = parse_release_metadata(release)
        self.assertEqual(result["version"], "0.1.1")
        self.assertEqual(
            set(result["assets"]),
            {"manifest.json", "manifest.sig", "smbkdv-update.tar.gz"},
        )

        release["assets"].append({
            "name": "smbkdv-os-debian13-amd64.iso",
            "browser_download_url": "https://github.com/Podpeedami/smbkdv-os/releases/download/v0.1.1/smbkdv-os-debian13-amd64.iso",
        })
        result = parse_release_metadata(release)
        self.assertNotIn("smbkdv-os-debian13-amd64.iso", result["assets"])

    def test_accepts_known_bootstrap_assets(self):
        from updater.daemon import parse_release_metadata

        release = {
            "tag_name": "v0.1.6",
            "draft": False,
            "prerelease": False,
            "assets": [
                {"name": "manifest.json", "browser_download_url": "https://github.com/Podpeedami/smbkdv-os/releases/download/v0.1.6/manifest.json"},
                {"name": "manifest.sig", "browser_download_url": "https://github.com/Podpeedami/smbkdv-os/releases/download/v0.1.6/manifest.sig"},
                {"name": "smbkdv-update.tar.gz", "browser_download_url": "https://github.com/Podpeedami/smbkdv-os/releases/download/v0.1.6/smbkdv-update.tar.gz"},
                {"name": "smbkdv-bootstrap-0.1.6.tar.gz", "browser_download_url": "https://github.com/Podpeedami/smbkdv-os/releases/download/v0.1.6/smbkdv-bootstrap-0.1.6.tar.gz"},
                {"name": "smbkdv-bootstrap-0.1.6.tar.gz.sha256", "browser_download_url": "https://github.com/Podpeedami/smbkdv-os/releases/download/v0.1.6/smbkdv-bootstrap-0.1.6.tar.gz.sha256"},
            ],
        }

        result = parse_release_metadata(release)
        self.assertEqual(result["version"], "0.1.6")
        self.assertEqual(
            set(result["assets"]),
            {"manifest.json", "manifest.sig", "smbkdv-update.tar.gz"},
        )

    def test_rejects_unknown_extra_asset(self):
        from updater.daemon import parse_release_metadata

        release = {
            "tag_name": "v0.1.6",
            "draft": False,
            "prerelease": False,
            "assets": [
                {"name": "manifest.json", "browser_download_url": "https://github.com/Podpeedami/smbkdv-os/releases/download/v0.1.6/manifest.json"},
                {"name": "manifest.sig", "browser_download_url": "https://github.com/Podpeedami/smbkdv-os/releases/download/v0.1.6/manifest.sig"},
                {"name": "smbkdv-update.tar.gz", "browser_download_url": "https://github.com/Podpeedami/smbkdv-os/releases/download/v0.1.6/smbkdv-update.tar.gz"},
                {"name": "unknown.zip", "browser_download_url": "https://github.com/Podpeedami/smbkdv-os/releases/download/v0.1.6/unknown.zip"},
            ],
        }

        with self.assertRaises(ValueError):
            parse_release_metadata(release)

    def test_allows_smb_manager_component(self):
        from updater.daemon import ALLOWED_COMPONENTS

        self.assertIn("smb-manager", ALLOWED_COMPONENTS)

    def test_rejects_missing_asset(self):
        from updater.daemon import parse_release_metadata

        release = {
            "tag_name": "v0.1.1",
            "draft": False,
            "prerelease": False,
            "assets": [
                {"name": "manifest.json", "browser_download_url": "https://github.com/Podpeedami/smbkdv-os/releases/download/v0.1.1/manifest.json"},
                {"name": "manifest.sig", "browser_download_url": "https://github.com/Podpeedami/smbkdv-os/releases/download/v0.1.1/manifest.sig"},
            ],
        }
        with self.assertRaises(ValueError):
            parse_release_metadata(release)

    def test_rejects_duplicate_asset_names(self):
        from updater.daemon import parse_release_metadata

        release = {
            "tag_name": "v0.1.1",
            "draft": False,
            "prerelease": False,
            "assets": [
                {"name": "manifest.json", "browser_download_url": "https://github.com/Podpeedami/smbkdv-os/releases/download/v0.1.1/manifest.json"},
                {"name": "manifest.json", "browser_download_url": "https://github.com/Podpeedami/smbkdv-os/releases/download/v0.1.1/manifest.sig"},
                {"name": "manifest.sig", "browser_download_url": "https://github.com/Podpeedami/smbkdv-os/releases/download/v0.1.1/smbkdv-update.tar.gz"},
                {"name": "smbkdv-update.tar.gz", "browser_download_url": "https://github.com/Podpeedami/smbkdv-os/releases/download/v0.1.1/smbkdv-update.tar.gz"},
            ],
        }
        with self.assertRaises(ValueError):
            parse_release_metadata(release)

    def test_rejects_draft_and_prerelease(self):
        from updater.daemon import parse_release_metadata

        for field in ("draft", "prerelease"):
            release = {
                "tag_name": "v0.1.1",
                "draft": field == "draft",
                "prerelease": field == "prerelease",
                "assets": [],
            }
            with self.subTest(field=field), self.assertRaises(ValueError):
                parse_release_metadata(release)

    def test_rejects_untrusted_download_host(self):
        from updater.daemon import parse_release_metadata

        release = {
            "tag_name": "v0.1.1",
            "draft": False,
            "prerelease": False,
            "assets": [
                {"name": "manifest.json", "browser_download_url": "https://evil.test/a"},
                {"name": "manifest.sig", "browser_download_url": "https://github.com/Podpeedami/smbkdv-os/releases/download/v0.1.1/manifest.sig"},
                {"name": "smbkdv-update.tar.gz", "browser_download_url": "https://github.com/Podpeedami/smbkdv-os/releases/download/v0.1.1/smbkdv-update.tar.gz"},
            ],
        }
        with self.assertRaises(ValueError):
            parse_release_metadata(release)


class LatestReleaseFetchTests(unittest.TestCase):
    class Response:
        def __init__(self, body, status=200):
            self.body = body
            self.status = status
            self.headers = {}
            self.closed = False

        def getcode(self):
            return self.status

        def read(self, limit):
            return self.body[:limit]

        def close(self):
            self.closed = True

    class Opener:
        def __init__(self, response):
            self.response = response
            self.request = None
            self.timeout = None

        def open(self, request, timeout):
            self.request = request
            self.timeout = timeout
            return self.response

    @staticmethod
    def release_body():
        return json.dumps({
            "tag_name": "v0.1.1",
            "draft": False,
            "prerelease": False,
            "assets": [
                {
                    "name": "manifest.json",
                    "browser_download_url":
                        "https://github.com/Podpeedami/smbkdv-os/releases/download/v0.1.1/manifest.json",
                },
                {
                    "name": "manifest.sig",
                    "browser_download_url":
                        "https://github.com/Podpeedami/smbkdv-os/releases/download/v0.1.1/manifest.sig",
                },
                {
                    "name": "smbkdv-update.tar.gz",
                    "browser_download_url":
                        "https://github.com/Podpeedami/smbkdv-os/releases/download/v0.1.1/smbkdv-update.tar.gz",
                },
            ],
        }).encode("utf-8")

    def test_fetches_latest_release_from_fixed_api(self):
        from updater.daemon import fetch_latest_release

        response = self.Response(self.release_body())
        opener = self.Opener(response)

        result = fetch_latest_release(opener=opener)

        self.assertEqual(result["version"], "0.1.1")
        self.assertEqual(
            opener.request.full_url,
            "https://api.github.com/repos/Podpeedami/smbkdv-os/releases/latest",
        )
        self.assertEqual(opener.timeout, 10)
        self.assertEqual(
            opener.request.get_header("User-agent"),
            "SMBKDV-Updater",
        )
        self.assertTrue(response.closed)

    def test_rejects_oversized_api_response(self):
        from updater.daemon import fetch_latest_release

        opener = self.Opener(self.Response(b"x" * (256 * 1024 + 1)))
        with self.assertRaises(ValueError):
            fetch_latest_release(opener=opener)

    def test_rejects_invalid_json(self):
        from updater.daemon import fetch_latest_release

        opener = self.Opener(self.Response(b"{invalid json"))
        with self.assertRaises(ValueError):
            fetch_latest_release(opener=opener)

    def test_rejects_non_200_status(self):
        from updater.daemon import fetch_latest_release

        opener = self.Opener(self.Response(b"{}", status=404))
        with self.assertRaises(ValueError):
            fetch_latest_release(opener=opener)


class LatestReleaseNetworkSecurityTests(unittest.TestCase):
    def test_redirect_handler_refuses_redirect(self):
        from updater.daemon import _NoRedirect

        handler = _NoRedirect()
        result = handler.redirect_request(
            None, None, 302, "Found", {}, "https://evil.example/steal"
        )
        self.assertIsNone(result)

    def test_network_error_is_reported_as_value_error(self):
        import urllib.error
        from updater.daemon import fetch_latest_release

        class BrokenOpener:
            def open(self, request, timeout):
                raise urllib.error.URLError("connection failed")

        with self.assertRaisesRegex(ValueError, "unable to contact GitHub"):
            fetch_latest_release(opener=BrokenOpener())


class ActionHandlerTests(unittest.TestCase):
    def test_check_returns_verified_release_information(self):
        from updater.daemon import handle_action

        def fake_fetch():
            return {
                "version": "0.1.1",
                "tag": "v0.1.1",
                "assets": {
                    "manifest.json": "https://github.com/example/manifest.json",
                    "manifest.sig": "https://github.com/example/manifest.sig",
                    "smbkdv-update.tar.gz": "https://github.com/example/update.tar.gz",
                },
            }

        def fake_verify(release):
            self.assertEqual(release["version"], "0.1.1")
            return {"components": ["dashboard", "disk-agent"]}

        with tempfile.TemporaryDirectory() as temp:
            install_root = Path(temp)
            version_file = install_root / "etc/smbkdv/version"
            version_file.parent.mkdir(parents=True)
            version_file.write_text("0.1.0\n", encoding="utf-8")

            result = handle_action(
                "check",
                release_fetcher=fake_fetch,
                release_verifier=fake_verify,
                install_root=install_root,
            )

        self.assertTrue(result["ok"])
        self.assertEqual(result["latest_version"], "0.1.1")
        self.assertEqual(result["installed_version"], "0.1.0")
        self.assertTrue(result["version_known"])
        self.assertTrue(result["update_available"])
        self.assertEqual(result["components"], ["dashboard", "disk-agent"])
        self.assertTrue(result["verified"])
        self.assertTrue(result["installable"])
        self.assertEqual(result["phase"], "update_available")

    def test_check_reports_network_failure(self):
        from updater.daemon import handle_action

        def broken_fetch():
            raise ValueError("unable to contact GitHub Releases")

        result = handle_action("check", release_fetcher=broken_fetch)

        self.assertFalse(result["ok"])
        self.assertIn("unable to contact GitHub", result["error"])

    def test_status_action_is_preserved(self):
        from updater.daemon import handle_action

        result = handle_action("status")
        self.assertTrue(result["ok"])
        self.assertEqual(result["service"], "smbkdv-updater")

    def test_unknown_action_is_rejected(self):
        from updater.daemon import handle_action

        result = handle_action("unknown")
        self.assertFalse(result["ok"])


class TrustedPublicKeyStatusTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.private = self.base / "private.pem"
        self.public = self.base / "public.pem"

    def tearDown(self):
        self.temp.cleanup()

    def make_key(self):
        import subprocess

        subprocess.run(
            ["openssl", "genpkey", "-algorithm", "ED25519",
             "-out", str(self.private)],
            check=True, capture_output=True,
        )
        subprocess.run(
            ["openssl", "pkey", "-in", str(self.private),
             "-pubout", "-out", str(self.public)],
            check=True, capture_output=True,
        )

    def test_missing_key_disables_updates(self):
        from updater.daemon import get_status

        result = get_status(self.base / "missing.pem")
        self.assertFalse(result["trusted_key_configured"])
        self.assertFalse(result["updates_enabled"])
        self.assertEqual(result["phase"], "not_configured")

    def test_invalid_key_disables_updates(self):
        from updater.daemon import get_status

        invalid = self.base / "invalid.pem"
        invalid.write_text("not a public key", encoding="utf-8")

        result = get_status(invalid)
        self.assertFalse(result["trusted_key_configured"])
        self.assertFalse(result["updates_enabled"])

    def test_valid_ed25519_key_enables_updates(self):
        from updater.daemon import get_status

        self.make_key()
        result = get_status(self.public)

        self.assertTrue(result["trusted_key_configured"])
        self.assertTrue(result["updates_enabled"])
        self.assertEqual(result["phase"], "key_configured")

    def test_symlink_key_is_rejected(self):
        from updater.daemon import get_status

        self.make_key()
        link = self.base / "linked.pem"
        link.symlink_to(self.public)

        result = get_status(link)
        self.assertFalse(result["trusted_key_configured"])
        self.assertFalse(result["updates_enabled"])

    def test_release_verifier_rejects_symlink_before_assets(self):
        from unittest.mock import patch
        import updater.daemon as daemon
        from updater.updater import UpdateError

        self.make_key()
        link = self.base / "linked-release-key.pem"
        link.symlink_to(self.public)

        release = {
            "version": "1.2.3",
            "assets": {
                "manifest.json": "https://github.com/releases/manifest.json",
                "manifest.sig": "https://github.com/releases/manifest.sig",
            },
        }

        with patch.object(daemon, "download_release_asset") as downloader:
            with self.assertRaisesRegex(
                UpdateError, "Trusted production public key is not configured"
            ):
                daemon.verify_latest_release(
                    release,
                    public_key_path=link,
                )

            downloader.assert_not_called()


    def test_installed_version_is_reported(self):
        from updater.daemon import get_status

        version_file = self.base / "version"
        version_file.write_text("1.2.3\n", encoding="utf-8")

        result = get_status(
            self.base / "missing.pem",
            version_file=version_file,
        )

        self.assertEqual(result["installed_version"], "1.2.3")
        self.assertTrue(result["version_known"])

    def test_missing_installed_version_is_unknown(self):
        from updater.daemon import get_status

        result = get_status(
            self.base / "missing.pem",
            version_file=self.base / "missing-version",
        )

        self.assertIsNone(result["installed_version"])
        self.assertFalse(result["version_known"])

    def test_invalid_installed_version_is_unknown(self):
        from updater.daemon import get_status

        version_file = self.base / "version"
        version_file.write_text("not-a-version\n", encoding="utf-8")

        result = get_status(
            self.base / "missing.pem",
            version_file=version_file,
        )

        self.assertIsNone(result["installed_version"])
        self.assertFalse(result["version_known"])

    def test_symlink_installed_version_is_unknown(self):
        from updater.daemon import get_status

        target = self.base / "real-version"
        target.write_text("1.2.3\n", encoding="utf-8")
        link = self.base / "version-link"
        link.symlink_to(target)

        result = get_status(
            self.base / "missing.pem",
            version_file=link,
        )

        self.assertIsNone(result["installed_version"])
        self.assertFalse(result["version_known"])

    def test_positional_public_key_path_remains_supported(self):
        from updater.daemon import get_status

        version_file = self.base / "version"
        version_file.write_text("1.2.3\n", encoding="utf-8")

        result = get_status(self.base / "missing.pem", version_file=version_file)

        self.assertFalse(result["trusted_key_configured"])
        self.assertEqual(result["installed_version"], "1.2.3")


class PrepareUpdateTests(unittest.TestCase):
    PLAN_ID = "a" * 32

    def make_archive(self):
        content = b"test dashboard update"
        buffer = io.BytesIO()

        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            info = tarfile.TarInfo("dashboard/server.py")
            info.size = len(content)
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(content))

        return buffer.getvalue()

    def make_inputs(self, archive_bytes):
        digest = hashlib.sha256(archive_bytes).hexdigest()

        release = {
            "version": "1.2.3",
            "assets": {
                "smbkdv-update.tar.gz":
                    "https://github.com/Podpeedami/smbkdv-os/releases/download/v1.2.3/smbkdv-update.tar.gz"
            },
        }

        manifest = {
            "version": "1.2.3",
            "components": ["dashboard"],
            "archive": {
                "file": "smbkdv-update.tar.gz",
                "sha256": digest,
            },
        }

        def downloader(url, destination, max_size):
            self.assertEqual(
                url,
                release["assets"]["smbkdv-update.tar.gz"],
            )
            self.assertLessEqual(len(archive_bytes), max_size)
            Path(destination).write_bytes(archive_bytes)

        return release, manifest, downloader

    def test_prepare_downloads_verifies_and_extracts_archive(self):
        archive_bytes = self.make_archive()
        release, manifest, downloader = self.make_inputs(archive_bytes)

        with tempfile.TemporaryDirectory() as temp:
            state_dir = Path(temp) / "state"

            result = prepare_update(
                release,
                manifest,
                state_dir,
                asset_downloader=downloader,
                plan_id_factory=lambda: self.PLAN_ID,
            )

            plan_dir = state_dir / self.PLAN_ID
            payload_file = plan_dir / "payload/dashboard/server.py"
            plan_file = plan_dir / "plan.json"

            self.assertTrue(result["ok"])
            self.assertEqual(result["phase"], "prepared")
            self.assertTrue(result["verified"])
            self.assertTrue(result["archive_verified"])
            self.assertTrue(result["installable"])
            self.assertEqual(result["latest_version"], "1.2.3")
            self.assertTrue(payload_file.is_file())
            self.assertEqual(payload_file.read_bytes(), b"test dashboard update")
            self.assertTrue(plan_file.is_file())
            self.assertFalse((plan_dir / "update.tar.gz").exists())

            plan = json.loads(plan_file.read_text(encoding="utf-8"))
            self.assertEqual(plan["plan_id"], self.PLAN_ID)
            self.assertEqual(plan["status"], "prepared")
            self.assertEqual(plan["expires_at"] - plan["created_at"], 1800)

    def test_prepare_rejects_wrong_archive_hash_and_cleans_plan(self):
        archive_bytes = self.make_archive()
        release, manifest, downloader = self.make_inputs(archive_bytes)
        manifest["archive"]["sha256"] = "0" * 64

        with tempfile.TemporaryDirectory() as temp:
            state_dir = Path(temp) / "state"

            with self.assertRaises(Exception):
                prepare_update(
                    release,
                    manifest,
                    state_dir,
                    asset_downloader=downloader,
                    plan_id_factory=lambda: self.PLAN_ID,
                )

            self.assertFalse((state_dir / self.PLAN_ID).exists())

    def test_prepare_rejects_invalid_archive_and_cleans_plan(self):
        archive_bytes = b"this is not a tar archive"
        release, manifest, downloader = self.make_inputs(archive_bytes)

        with tempfile.TemporaryDirectory() as temp:
            state_dir = Path(temp) / "state"

            with self.assertRaises(Exception):
                prepare_update(
                    release,
                    manifest,
                    state_dir,
                    asset_downloader=downloader,
                    plan_id_factory=lambda: self.PLAN_ID,
                )

            self.assertFalse((state_dir / self.PLAN_ID).exists())


class InstallPreparedUpdateTests(unittest.TestCase):
    PLAN_ID = "b" * 32

    def make_plan(self, base):
        state = base / "state"
        plan_dir = state / self.PLAN_ID
        payload = plan_dir / "payload/dashboard"
        payload.mkdir(parents=True)

        (payload / "server.py").write_text("NEW VERSION", encoding="utf-8")

        plan = {
            "schema_version": 1,
            "plan_id": self.PLAN_ID,
            "version": "1.2.3",
            "components": ["dashboard"],
            "created_at": 100,
            "expires_at": 1900,
            "status": "prepared",
        }
        (plan_dir / "plan.json").write_text(
            json.dumps(plan), encoding="utf-8"
        )
        return state, plan_dir

    def make_install_root(self, base):
        root = base / "installed"
        target = root / "opt/smbkdv-dashboard/server.py"
        target.parent.mkdir(parents=True)
        target.write_text("OLD VERSION", encoding="utf-8")

        version_file = root / "etc/smbkdv/version"
        version_file.parent.mkdir(parents=True)
        version_file.write_text("1.2.2\n", encoding="utf-8")

        return root, target

    def read_plan(self, plan_dir):
        return json.loads(
            (plan_dir / "plan.json").read_text(encoding="utf-8")
        )

    def test_successful_install(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            state, plan_dir = self.make_plan(base)
            root, target = self.make_install_root(base)
            restarted = []

            result = install_prepared_update(
                self.PLAN_ID,
                "1.2.3",
                state_dir=state,
                install_root=root,
                now=200,
                restart_services=lambda services: restarted.extend(services),
                health_check=lambda: True,
            )

            self.assertTrue(result["ok"], result)
            self.assertEqual(result["phase"], "installed")
            self.assertEqual(target.read_text(encoding="utf-8"), "NEW VERSION")
            self.assertEqual(
                (root / "etc/smbkdv/version").read_text(encoding="utf-8"),
                "1.2.3\n",
            )
            self.assertEqual(
                self.read_plan(plan_dir)["status"], "installed"
            )
            self.assertIn("smbkdv-dashboard.service", restarted)
            self.assertTrue(
                (state / "backups" / self.PLAN_ID /
                 "opt/smbkdv-dashboard/server.py").is_file()
            )

    def test_rejects_reuse_of_installed_plan(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            state, plan_dir = self.make_plan(base)
            root, _ = self.make_install_root(base)

            first = install_prepared_update(
                self.PLAN_ID, "1.2.3",
                state_dir=state, install_root=root, now=200,
                restart_services=lambda services: None,
                health_check=lambda: True,
            )
            self.assertTrue(first["ok"], first)

            second = install_prepared_update(
                self.PLAN_ID, "1.2.3",
                state_dir=state, install_root=root, now=200,
                restart_services=lambda services: None,
                health_check=lambda: True,
            )
            self.assertFalse(second["ok"])
            self.assertEqual(
                self.read_plan(plan_dir)["status"], "installed"
            )

    def test_wrong_version_does_not_start_install(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            state, plan_dir = self.make_plan(base)
            root, target = self.make_install_root(base)

            result = install_prepared_update(
                self.PLAN_ID, "9.9.9",
                state_dir=state, install_root=root, now=200,
                restart_services=lambda services: None,
                health_check=lambda: True,
            )

            self.assertFalse(result["ok"])
            self.assertEqual(target.read_text(encoding="utf-8"), "OLD VERSION")
            self.assertEqual(
                self.read_plan(plan_dir)["status"], "prepared"
            )

    def test_health_failure_rolls_back_and_marks_plan_failed(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            state, plan_dir = self.make_plan(base)
            root, target = self.make_install_root(base)
            restarted = []

            result = install_prepared_update(
                self.PLAN_ID, "1.2.3",
                state_dir=state, install_root=root, now=200,
                restart_services=lambda services: restarted.append(services),
                health_check=lambda: False,
            )

            self.assertFalse(result["ok"])
            self.assertEqual(result["phase"], "install_failed")
            self.assertEqual(target.read_text(encoding="utf-8"), "OLD VERSION")
            self.assertEqual(
                (root / "etc/smbkdv/version").read_text(encoding="utf-8"),
                "1.2.2\n",
            )
            self.assertEqual(
                self.read_plan(plan_dir)["status"], "failed"
            )
            self.assertEqual(len(restarted), 2)

    def test_downgrade_is_rejected_without_changing_installation(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            state, plan_dir = self.make_plan(base)
            root, target = self.make_install_root(base)

            version_file = root / "etc/smbkdv/version"
            version_file.write_text("1.2.4\n", encoding="utf-8")

            result = install_prepared_update(
                self.PLAN_ID, "1.2.3",
                state_dir=state, install_root=root, now=200,
                restart_services=lambda services: self.fail(
                    "Services must not restart for a downgrade"
                ),
                health_check=lambda: True,
            )

            self.assertFalse(result["ok"])
            self.assertIn("Refusing to install", result["error"])
            self.assertEqual(target.read_text(encoding="utf-8"), "OLD VERSION")
            self.assertEqual(version_file.read_text(encoding="utf-8"), "1.2.4\n")
            self.assertEqual(self.read_plan(plan_dir)["status"], "prepared")

    def test_same_version_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            state, plan_dir = self.make_plan(base)
            root, target = self.make_install_root(base)

            version_file = root / "etc/smbkdv/version"
            version_file.write_text("1.2.3\n", encoding="utf-8")

            result = install_prepared_update(
                self.PLAN_ID, "1.2.3",
                state_dir=state, install_root=root, now=200,
                restart_services=lambda services: self.fail(
                    "Services must not restart for the same version"
                ),
                health_check=lambda: True,
            )

            self.assertFalse(result["ok"])
            self.assertIn("Refusing to install", result["error"])
            self.assertEqual(target.read_text(encoding="utf-8"), "OLD VERSION")
            self.assertEqual(version_file.read_text(encoding="utf-8"), "1.2.3\n")
            self.assertEqual(self.read_plan(plan_dir)["status"], "prepared")

    def test_missing_installed_version_rejects_install(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            state, plan_dir = self.make_plan(base)
            root, target = self.make_install_root(base)
            (root / "etc/smbkdv/version").unlink()

            result = install_prepared_update(
                self.PLAN_ID, "1.2.3",
                state_dir=state, install_root=root, now=200,
                restart_services=lambda services: self.fail(
                    "Services must not restart without a known version"
                ),
                health_check=lambda: True,
            )

            self.assertFalse(result["ok"])
            self.assertIn("version is missing", result["error"])
            self.assertEqual(target.read_text(encoding="utf-8"), "OLD VERSION")
            self.assertEqual(self.read_plan(plan_dir)["status"], "prepared")

    def test_invalid_installed_version_rejects_install(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            state, plan_dir = self.make_plan(base)
            root, target = self.make_install_root(base)
            version_file = root / "etc/smbkdv/version"
            version_file.write_text("not-a-version\n", encoding="utf-8")

            result = install_prepared_update(
                self.PLAN_ID, "1.2.3",
                state_dir=state, install_root=root, now=200,
                restart_services=lambda services: self.fail(
                    "Services must not restart with an invalid version"
                ),
                health_check=lambda: True,
            )

            self.assertFalse(result["ok"])
            self.assertIn("Invalid SMBKDV version", result["error"])
            self.assertEqual(target.read_text(encoding="utf-8"), "OLD VERSION")
            self.assertEqual(version_file.read_text(encoding="utf-8"), "not-a-version\n")
            self.assertEqual(self.read_plan(plan_dir)["status"], "prepared")

    def test_expired_plan_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            state, plan_dir = self.make_plan(base)
            root, target = self.make_install_root(base)

            result = install_prepared_update(
                self.PLAN_ID, "1.2.3",
                state_dir=state, install_root=root, now=1900,
                restart_services=lambda services: None,
                health_check=lambda: True,
            )

            self.assertFalse(result["ok"])
            self.assertEqual(target.read_text(encoding="utf-8"), "OLD VERSION")
            self.assertEqual(
                self.read_plan(plan_dir)["status"], "prepared"
            )

    def test_payload_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            state, plan_dir = self.make_plan(base)
            root, target = self.make_install_root(base)

            payload = plan_dir / "payload"
            outside = base / "outside"
            outside.mkdir()
            (outside / "dashboard").mkdir()
            (outside / "dashboard/server.py").write_text(
                "MALICIOUS VERSION", encoding="utf-8"
            )

            import shutil
            shutil.rmtree(payload)
            payload.symlink_to(outside, target_is_directory=True)

            result = install_prepared_update(
                self.PLAN_ID, "1.2.3",
                state_dir=state, install_root=root, now=200,
                restart_services=lambda services: None,
                health_check=lambda: True,
            )

            self.assertFalse(result["ok"])
            self.assertEqual(target.read_text(encoding="utf-8"), "OLD VERSION")
            self.assertEqual(
                self.read_plan(plan_dir)["status"], "prepared"
            )


    def test_concurrent_install_is_rejected_without_touching_first_install(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            state, plan_dir = self.make_plan(base)
            root, target = self.make_install_root(base)

            install_entered = threading.Event()
            allow_install_to_finish = threading.Event()
            restart_calls = []
            first_results = []

            def restart(services):
                restart_calls.append(tuple(services))
                install_entered.set()
                if not allow_install_to_finish.wait(timeout=5):
                    raise RuntimeError("Timed out waiting for test release")

            def first_install():
                first_results.append(
                    install_prepared_update(
                        self.PLAN_ID,
                        "1.2.3",
                        state_dir=state,
                        install_root=root,
                        now=200,
                        restart_services=restart,
                        health_check=lambda: True,
                    )
                )

            worker = threading.Thread(target=first_install)
            worker.start()

            try:
                self.assertTrue(
                    install_entered.wait(timeout=5),
                    "First installation did not reach service restart",
                )

                second = install_prepared_update(
                    self.PLAN_ID,
                    "1.2.3",
                    state_dir=state,
                    install_root=root,
                    now=200,
                    restart_services=lambda services: self.fail(
                        "Second installation must not restart services"
                    ),
                    health_check=lambda: True,
                )

                self.assertFalse(second["ok"])
                self.assertEqual(second["phase"], "install_in_progress")
                self.assertEqual(self.read_plan(plan_dir)["status"], "installing")
            finally:
                allow_install_to_finish.set()
                worker.join(timeout=10)

            self.assertFalse(worker.is_alive(), "First installation thread did not finish")
            self.assertEqual(len(first_results), 1)
            self.assertTrue(first_results[0]["ok"], first_results[0])
            self.assertEqual(len(restart_calls), 1)
            self.assertEqual(self.read_plan(plan_dir)["status"], "installed")
            self.assertEqual(target.read_text(encoding="utf-8"), "NEW VERSION")


    def test_install_lock_is_released_after_failed_install(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            state, plan_dir = self.make_plan(base)
            root, target = self.make_install_root(base)

            failed = install_prepared_update(
                self.PLAN_ID,
                "1.2.3",
                state_dir=state,
                install_root=root,
                now=200,
                restart_services=lambda services: None,
                health_check=lambda: False,
            )

            self.assertFalse(failed["ok"])
            self.assertEqual(self.read_plan(plan_dir)["status"], "failed")
            self.assertEqual(target.read_text(encoding="utf-8"), "OLD VERSION")

            # A separate valid plan must be installable after rollback.
            second_id = "d" * 32
            second_dir = state / second_id
            second_payload = second_dir / "payload/dashboard"
            second_payload.mkdir(parents=True)
            (second_payload / "server.py").write_text(
                "SECOND VERSION", encoding="utf-8"
            )

            plan = self.read_plan(plan_dir)
            plan["plan_id"] = second_id
            plan["status"] = "prepared"
            (second_dir / "plan.json").write_text(
                json.dumps(plan), encoding="utf-8"
            )

            second = install_prepared_update(
                second_id,
                "1.2.3",
                state_dir=state,
                install_root=root,
                now=200,
                restart_services=lambda services: None,
                health_check=lambda: True,
            )

            self.assertTrue(second["ok"], second)
            self.assertEqual(
                (root / "opt/smbkdv-dashboard/server.py").read_text(
                    encoding="utf-8"
                ),
                "SECOND VERSION",
            )
            self.assertEqual(
                json.loads((second_dir / "plan.json").read_text())["status"],
                "installed",
            )


class BackgroundInstallJobTests(unittest.TestCase):
    def test_install_is_queued_and_job_state_is_persisted(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)

            class FakeThread:
                def __init__(self, **kwargs):
                    self.kwargs = kwargs
                def start(self):
                    pass

            with patch.object(daemon.threading, "Thread", FakeThread):
                queued = daemon.start_install_job(
                    "a" * 32, "1.2.3", state_dir=state,
                )

            self.assertTrue(queued["ok"], queued)
            self.assertEqual(queued["phase"], "queued")
            job = daemon.get_install_job(queued["job_id"], state)
            self.assertTrue(job["ok"], job)
            self.assertEqual(job["status"], "queued")
            self.assertEqual(job["plan_id"], "a" * 32)
            self.assertEqual(job["version"], "1.2.3")

    def test_only_one_active_background_job_is_accepted(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)

            class FakeThread:
                def __init__(self, **kwargs):
                    pass
                def start(self):
                    pass

            with patch.object(daemon.threading, "Thread", FakeThread):
                first = daemon.start_install_job(
                    "a" * 32, "1.2.3", state_dir=state,
                )
                second = daemon.start_install_job(
                    "b" * 32, "1.2.4", state_dir=state,
                )

            self.assertTrue(first["ok"], first)
            self.assertFalse(second["ok"])
            self.assertEqual(second["phase"], "install_in_progress")
            self.assertEqual(second["job_id"], first["job_id"])

    def test_interrupted_job_is_marked_failed_on_updater_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            class FakeThread:
                def __init__(self, **kwargs):
                    pass
                def start(self):
                    pass

            with patch.object(daemon.threading, "Thread", FakeThread):
                queued = daemon.start_install_job(
                    "a" * 32, "1.2.3", state_dir=state,
                )
            daemon._recover_interrupted_jobs(state)
            job = daemon.get_install_job(queued["job_id"], state)
            self.assertEqual(job["status"], "failed")
            self.assertEqual(job["phase"], "interrupted")
            self.assertIn("interrupted", job["error"].lower())


class RequestHandlerInstallTests(unittest.TestCase):
    def test_install_request_forwards_plan_and_version(self):
        import socket
        from unittest.mock import patch
        import updater.daemon as daemon

        plan_id = "c" * 32
        version = "1.2.3"

        client, server_socket = socket.socketpair()
        try:
            client.sendall(
                json.dumps({
                    "action": "install",
                    "plan_id": plan_id,
                    "confirm_version": version,
                }).encode("utf-8") + b"\n"
            )
            client.shutdown(socket.SHUT_WR)

            with patch.object(
                daemon,
                "handle_action",
                return_value={"ok": True, "phase": "installed"},
            ) as mocked:
                daemon.RequestHandler(
                    server_socket,
                    ("local", 0),
                    None,
                )

            response = client.makefile("rb").readline()
            self.assertEqual(
                json.loads(response),
                {"ok": True, "phase": "installed"},
            )
            mocked.assert_called_once_with(
                "install",
                plan_id=plan_id,
                confirm_version=version,
            )
        finally:
            client.close()
            server_socket.close()


    def test_reply_handles_disconnected_client(self):
        import io
        from unittest.mock import patch
        import updater.daemon as daemon

        handler = object.__new__(daemon.RequestHandler)
        handler.wfile = io.BytesIO()

        with patch.object(handler.wfile, "write", side_effect=BrokenPipeError):
            with self.assertLogs("smbkdv.updater", level="WARNING") as logs:
                handler._reply({"ok": True})

        self.assertIn("Client disconnected", logs.output[0])


class UpdateDiagnosticsTests(unittest.TestCase):
    def test_service_health_check_passes(self):
        completed = __import__("subprocess").CompletedProcess(
            args=[], returncode=0
        )
        with patch("subprocess.run", return_value=completed):
            self.assertTrue(
                daemon._check_updated_services(["smb-disk-agent.service"])
            )

    def test_inactive_service_is_logged(self):
        completed = __import__("subprocess").CompletedProcess(
            args=[], returncode=3
        )
        with patch("subprocess.run", return_value=completed):
            with self.assertLogs("smbkdv.updater", level="ERROR") as logs:
                self.assertFalse(
                    daemon._check_updated_services(["smb-disk-agent.service"])
                )
        self.assertIn("Service is not active", logs.output[0])

    def test_dashboard_health_check_passes(self):
        completed = __import__("subprocess").CompletedProcess(
            args=[], returncode=0
        )
        response = MagicMock()
        response.status = 200
        response.read.return_value = b"ok"
        context = MagicMock()
        context.__enter__.return_value = response

        with patch("subprocess.run", return_value=completed):
            with patch("urllib.request.urlopen", return_value=context):
                self.assertTrue(
                    daemon._check_updated_services(
                        ["smbkdv-dashboard.service"]
                    )
                )

    def test_dashboard_health_retries_until_ready(self):
        completed = __import__("subprocess").CompletedProcess(
            args=[], returncode=0
        )
        response = MagicMock()
        response.status = 200
        response.read.return_value = b"ok"
        context = MagicMock()
        context.__enter__.return_value = response

        with patch("subprocess.run", return_value=completed):
            with patch(
                "urllib.request.urlopen",
                side_effect=[OSError("server is starting"), context],
            ) as urlopen:
                with patch.object(daemon.time, "sleep") as sleep:
                    with patch.object(
                        daemon.time, "monotonic", side_effect=[0, 0]
                    ):
                        self.assertTrue(
                            daemon._check_updated_services(
                                ["smbkdv-dashboard.service"]
                            )
                        )

        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once_with(1.0)

    def test_dashboard_health_timeout_returns_false(self):
        completed = __import__("subprocess").CompletedProcess(
            args=[], returncode=0
        )

        with patch("subprocess.run", return_value=completed):
            with patch(
                "urllib.request.urlopen",
                side_effect=OSError("server unavailable"),
            ) as urlopen:
                with patch.object(
                    daemon.time, "monotonic", side_effect=[0, 30]
                ):
                    with self.assertLogs(
                        "smbkdv.updater", level="ERROR"
                    ) as logs:
                        self.assertFalse(
                            daemon._check_updated_services(
                                ["smbkdv-dashboard.service"]
                            )
                        )

        urlopen.assert_called_once()
        self.assertIn("within 30 seconds", logs.output[-1])

    def test_restart_failure_logs_systemctl_output(self):
        completed = __import__("subprocess").CompletedProcess(
            args=[],
            returncode=1,
            stdout="",
            stderr="simulated systemctl failure",
        )
        with patch("subprocess.run", return_value=completed):
            with self.assertLogs("smbkdv.updater", level="ERROR") as logs:
                with self.assertRaises(ApplyError):
                    daemon._restart_systemd_services(
                        ["smb-disk-agent.service"]
                    )
        self.assertIn("simulated systemctl failure", logs.output[0])


class SelfUpdateHandoffTests(unittest.TestCase):
    def test_worker_leaves_job_running_after_helper_handoff(self):
        with tempfile.TemporaryDirectory() as temporary:
            state_dir = Path(temporary)
            job_id = "a" * 32
            plan_id = "b" * 32
            with patch.object(
                daemon, "install_prepared_update",
                return_value={
                    "ok": True,
                    "phase": "handed_off",
                    "message": "handed to helper",
                },
            ) as install, patch.object(daemon, "_update_job") as update_job:
                daemon._run_install_job(
                    job_id, plan_id, "0.2.0", state_dir, Path("/")
                )
            install.assert_called_once()
            self.assertEqual(install.call_args.kwargs["job_id"], job_id)
            terminal_states = [
                call.kwargs.get("status")
                for call in update_job.call_args_list
                if call.kwargs.get("status") in {"succeeded", "failed"}
            ]
            self.assertEqual(terminal_states, [])

class SelfUpdateRecoveryPreflightTests(unittest.TestCase):
    def test_recovers_previous_transaction_before_new_handoff(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            helper = base / "smbkdv-updater-helper"
            helper.write_text("#!/usr/bin/python3\\n")
            request = base / "self-update-request.json"
            completed = daemon.subprocess.CompletedProcess(
                args=[str(helper), "recover"],
                returncode=0,
                stdout="committed\\n",
                stderr="",
            )

            with patch(
                "updater.daemon.subprocess.run",
                return_value=completed,
            ) as run:
                daemon._recover_previous_self_update(helper, request)

            run.assert_called_once_with(
                [str(helper), "recover"],
                stdout=daemon.subprocess.PIPE,
                stderr=daemon.subprocess.PIPE,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertFalse(request.exists())

    def test_refuses_pending_request_without_running_recovery(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            helper = base / "smbkdv-updater-helper"
            helper.write_text("#!/usr/bin/python3\\n")
            request = base / "self-update-request.json"
            request.write_text("{}\\n")

            with patch("updater.daemon.subprocess.run") as run:
                with self.assertRaisesRegex(
                    daemon.UpdateError, "request is still pending"
                ):
                    daemon._recover_previous_self_update(helper, request)

            run.assert_not_called()
            self.assertTrue(request.is_file())

    def test_recovery_failure_blocks_new_handoff(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            helper = base / "smbkdv-updater-helper"
            helper.write_text("#!/usr/bin/python3\\n")
            request = base / "self-update-request.json"
            failed = daemon.subprocess.CompletedProcess(
                args=[str(helper), "recover"],
                returncode=1,
                stdout="",
                stderr="transaction journal is invalid",
            )

            with patch(
                "updater.daemon.subprocess.run",
                return_value=failed,
            ):
                with self.assertRaisesRegex(
                    daemon.UpdateError, "transaction journal is invalid"
                ):
                    daemon._recover_previous_self_update(helper, request)

            self.assertFalse(request.exists())

