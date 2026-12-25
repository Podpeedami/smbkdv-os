#!/usr/bin/env python3
"""Restricted local control socket for the SMBKDV update service."""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import shutil
import socketserver
import stat
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from updater.apply import ApplyError, apply_update
from updater.updater import (
    MAX_ARCHIVE_SIZE,
    UpdateError,
    safe_extract_archive,
    verify_archive,
    verify_manifest,
)

LOGGER = logging.getLogger("smbkdv.updater")

# Only one OTA installation may run in this updater process.
_INSTALL_LOCK = threading.Lock()
_JOB_LOCK = threading.Lock()
JOB_ID_RE = re.compile(r"\A[0-9a-f]{32}\Z")

SOCKET_DIR = Path("/run/smbkdv-updater")
SOCKET_PATH = SOCKET_DIR / "updater.sock"
STATE_DIR = Path("/var/lib/smbkdv-updater")
PUBLIC_KEY = Path("/etc/smbkdv/ota-public.pem")
VERSION_FILE = Path("/etc/smbkdv/version")
MAX_REQUEST_SIZE = 8192


VERSION_RE = re.compile(r"\A[0-9]+\.[0-9]+\.[0-9]+\Z")


def _version_tuple(version: str) -> tuple[int, int, int]:
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        raise UpdateError("Invalid SMBKDV version")
    return tuple(int(part) for part in version.split("."))


def _read_installed_version(version_file=VERSION_FILE) -> str:
    path = Path(version_file)
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise UpdateError("Installed version file is not a regular file")
        version = path.read_text(encoding="utf-8", errors="strict").strip()
    except FileNotFoundError as exc:
        raise UpdateError("Installed SMBKDV version is missing") from exc
    except (OSError, UnicodeError) as exc:
        raise UpdateError("Cannot read installed SMBKDV version") from exc

    _version_tuple(version)
    return version


def _write_installed_version(version_file: Path, version: str) -> None:
    """Atomically commit the installed version after successful health checks."""
    _version_tuple(version)
    path = Path(version_file)
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)

    if path.is_symlink():
        raise UpdateError("Installed version file must not be a symlink")
    if path.exists() and not path.is_file():
        raise UpdateError("Installed version path is not a regular file")

    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=parent,
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(version + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)

ALLOWED_ACTIONS = {"status", "check", "prepare", "install", "job_status"}


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def parse_request(raw: bytes) -> dict:
    """Parse one bounded JSON-line request with an exact action schema."""
    if not isinstance(raw, bytes):
        raise ValueError("request must be bytes")

    if not raw or len(raw) > MAX_REQUEST_SIZE:
        raise ValueError("invalid request size")

    if not raw.endswith(b"\n") or raw.count(b"\n") != 1:
        raise ValueError("request must contain exactly one newline")

    try:
        request = json.loads(
            raw[:-1].decode("utf-8"),
            object_pairs_hook=_unique_object,
        )
    except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError("invalid JSON") from exc

    if not isinstance(request, dict):
        raise ValueError("request must be a JSON object")

    action = request.get("action")
    if not isinstance(action, str) or action not in ALLOWED_ACTIONS:
        raise ValueError("unsupported action")

    expected_fields = {
        "status": {"action"},
        "check": {"action"},
        "prepare": {"action"},
        "install": {"action", "plan_id", "confirm_version"},
        "job_status": {"action", "job_id"},
    }

    if set(request) != expected_fields[action]:
        raise ValueError("invalid request fields")

    if action == "job_status":
        if not isinstance(request["job_id"], str) or not JOB_ID_RE.fullmatch(request["job_id"]):
            raise ValueError("invalid update job ID")

    if action == "install":
        plan_id = request["plan_id"]
        version = request["confirm_version"]

        if not isinstance(plan_id, str) or not re.fullmatch(
            r"[0-9a-f]{32}", plan_id
        ):
            raise ValueError("invalid update plan ID")

        if not isinstance(version, str) or not re.fullmatch(
            r"[0-9]+\.[0-9]+\.[0-9]+", version
        ):
            raise ValueError("invalid confirmation version")

    return request


def parse_release_metadata(release: dict) -> dict:
    """Validate a stable GitHub Release and its three expected assets."""
    import re
    from urllib.parse import urlsplit

    if not isinstance(release, dict):
        raise ValueError("invalid release metadata")

    tag = release.get("tag_name")
    if not isinstance(tag, str) or not re.fullmatch(
        r"v[0-9]+\.[0-9]+\.[0-9]+", tag
    ):
        raise ValueError("invalid release tag")

    if release.get("draft") is not False:
        raise ValueError("draft releases are not supported")
    if release.get("prerelease") is not False:
        raise ValueError("prereleases are not supported")

    expected = {
        "manifest.json",
        "manifest.sig",
        "smbkdv-update.tar.gz",
    }
    raw_assets = release.get("assets")
    if not isinstance(raw_assets, list):
        raise ValueError("invalid release assets")

    assets = {}
    seen_assets = set()
    for item in raw_assets:
        if not isinstance(item, dict):
            raise ValueError("invalid release asset")

        name = item.get("name")
        url = item.get("browser_download_url")
        optional_bootstrap = (
            isinstance(name, str)
            and re.fullmatch(
                r"smbkdv-bootstrap-[0-9]+\.[0-9]+\.[0-9]+"
                r"\.tar\.gz(?:\.sha256)?",
                name,
            )
        )
        optional_iso = name == "smbkdv-os-debian13-amd64.iso"
        if (
            not isinstance(name, str)
            or (name not in expected and not optional_bootstrap and not optional_iso)
        ):
            raise ValueError("unexpected release asset")
        if name in seen_assets:
            raise ValueError("duplicate release asset")
        seen_assets.add(name)

        if not isinstance(url, str):
            raise ValueError("invalid release asset URL")

        parsed = urlsplit(url)
        expected_path = (
            f"/Podpeedami/smbkdv-os/releases/download/{tag}/{name}"
        )
        if (
            parsed.scheme != "https"
            or parsed.hostname != "github.com"
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port is not None
            or parsed.path != expected_path
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("untrusted release asset URL")

        if name in expected:
            assets[name] = url

    if set(assets) != expected:
        raise ValueError("release is missing required assets")

    return {
        "version": tag[1:],
        "tag": tag,
        "assets": assets,
    }



GITHUB_RELEASE_API = (
    "https://api.github.com/repos/Podpeedami/smbkdv-os/releases/latest"
)
MAX_RELEASE_RESPONSE = 256 * 1024
MAX_MANIFEST_DOWNLOAD = 64 * 1024
MAX_SIGNATURE_DOWNLOAD = 64
ASSET_DOWNLOAD_TIMEOUT = 20
ALLOWED_ASSET_HOSTS = {
    "github.com",
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
}
ALLOWED_COMPONENTS = {
    "dashboard",
    "smb-manager",
    "disk-agent",
    "network-agent",
    "network-config-agent",
    "updater",
}


class _NoRedirect(__import__("urllib.request", fromlist=["HTTPRedirectHandler"]).HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def fetch_latest_release(opener=None) -> dict:
    """Fetch and validate the latest stable release from the fixed GitHub API."""
    import urllib.error
    import urllib.request

    request = urllib.request.Request(
        GITHUB_RELEASE_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "SMBKDV-Updater",
        },
        method="GET",
    )

    client = opener or urllib.request.build_opener(_NoRedirect())

    try:
        response = client.open(request, timeout=10)
        try:
            status = getattr(response, "status", None)
            if status is None:
                status = response.getcode()
            if status != 200:
                raise ValueError("GitHub API returned an unexpected status")

            raw = response.read(MAX_RELEASE_RESPONSE + 1)
        finally:
            response.close()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ValueError("unable to contact GitHub Releases") from exc

    if not isinstance(raw, bytes) or len(raw) > MAX_RELEASE_RESPONSE:
        raise ValueError("GitHub release response is too large")

    try:
        release = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid GitHub release response") from exc

    return parse_release_metadata(release)


def _allowed_asset_url(url: str) -> bool:
    """Accept HTTPS URLs only from GitHub release asset hosts."""
    if not isinstance(url, str) or len(url) > 4096:
        return False
    try:
        parsed = urlsplit(url)
        return (
            parsed.scheme == "https"
            and parsed.hostname in ALLOWED_ASSET_HOSTS
            and parsed.username is None
            and parsed.password is None
            and parsed.port is None
            and not parsed.fragment
        )
    except ValueError:
        return False


class _SafeGitHubRedirect(urllib.request.HTTPRedirectHandler):
    """Allow redirects only to approved HTTPS GitHub asset hosts."""

    def redirect_request(
        self, request, response, code, message, headers, new_url
    ):
        if not _allowed_asset_url(new_url):
            return None
        return super().redirect_request(
            request, response, code, message, headers, new_url
        )


def download_release_asset(url: str, max_size: int, opener=None) -> bytes:
    """Download a bounded asset without following redirects to arbitrary hosts."""
    if not _allowed_asset_url(url):
        raise ValueError("release asset URL is not allowed")

    client = opener or urllib.request.build_opener(_SafeGitHubRedirect())
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/octet-stream",
            "User-Agent": "SMBKDV-Updater",
        },
        method="GET",
    )

    try:
        response = client.open(request, timeout=ASSET_DOWNLOAD_TIMEOUT)
        try:
            status = getattr(response, "status", None)
            if status is None:
                status = response.getcode()
            if status != 200:
                raise ValueError("GitHub asset returned an unexpected status")
            raw = response.read(max_size + 1)
        finally:
            response.close()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ValueError("unable to download GitHub release asset") from exc

    if not isinstance(raw, bytes) or len(raw) > max_size:
        raise ValueError("GitHub release asset is too large")
    return raw


def download_release_asset_to_file(url: str, destination: Path, max_size: int, opener=None) -> int:
    """Stream a bounded GitHub asset to disk without buffering it in RAM."""
    if not _allowed_asset_url(url):
        raise ValueError("release asset URL is not allowed")

    destination = Path(destination)
    if destination.exists() or destination.is_symlink():
        raise ValueError("download destination already exists")

    client = opener or urllib.request.build_opener(_SafeGitHubRedirect())
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/octet-stream",
            "User-Agent": "SMBKDV-Updater",
        },
        method="GET",
    )

    total = 0
    try:
        response = client.open(request, timeout=ASSET_DOWNLOAD_TIMEOUT)
        try:
            status = getattr(response, "status", None)
            if status is None:
                status = response.getcode()
            if status != 200:
                raise ValueError("GitHub asset returned an unexpected status")

            destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with destination.open("xb") as output:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_size:
                        raise ValueError("GitHub release asset is too large")
                    output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
        finally:
            response.close()
    except Exception:
        destination.unlink(missing_ok=True)
        raise

    if total == 0:
        destination.unlink(missing_ok=True)
        raise ValueError("GitHub release asset is empty")
    return total


def prepare_update(
    release: dict,
    manifest: dict,
    state_dir: Path,
    asset_downloader=None,
    plan_id_factory=None,
) -> dict:
    """Download, verify and safely stage an update without installing it."""
    state_dir = Path(state_dir)
    if state_dir.is_symlink():
        raise UpdateError("Updater state directory must not be a symlink")

    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not state_dir.is_dir():
        raise UpdateError("Updater state path is not a directory")
    os.chmod(state_dir, 0o700)

    plan_id = (plan_id_factory or (lambda: secrets.token_hex(16)))()
    if not isinstance(plan_id, str) or not re.fullmatch(r"[0-9a-f]{32}", plan_id):
        raise UpdateError("Invalid generated update plan ID")

    plan_dir = state_dir / plan_id
    if plan_dir.exists() or plan_dir.is_symlink():
        raise UpdateError("Update plan already exists")

    plan_dir.mkdir(mode=0o700)
    archive_path = plan_dir / "update.tar.gz"
    payload_dir = plan_dir / "payload"

    try:
        assets = release.get("assets")
        if not isinstance(assets, dict):
            raise UpdateError("GitHub release assets are missing")

        downloader = asset_downloader or download_release_asset_to_file
        downloader(
            assets.get("smbkdv-update.tar.gz"),
            archive_path,
            MAX_ARCHIVE_SIZE,
        )

        verify_archive(archive_path, manifest)
        safe_extract_archive(archive_path, payload_dir)
        archive_path.unlink()

        created_at = int(time.time())
        plan = {
            "schema_version": 1,
            "plan_id": plan_id,
            "version": release["version"],
            "components": manifest["components"],
            "created_at": created_at,
            "expires_at": created_at + 1800,
            "status": "prepared",
        }

        temporary = plan_dir / "plan.json.tmp"
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(plan, stream, ensure_ascii=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, plan_dir / "plan.json")

        return {
            "ok": True,
            "phase": "prepared",
            "plan_id": plan_id,
            "latest_version": release["version"],
            "components": manifest["components"],
            "verified": True,
            "archive_verified": True,
            "installable": True,
            "expires_at": plan["expires_at"],
            "message": "Update downloaded, verified and staged. Installation has not started.",
        }
    except Exception:
        shutil.rmtree(plan_dir, ignore_errors=True)
        raise


def verify_latest_release(release: dict, public_key_path=None, opener=None) -> dict:
    """Download and verify the signed manifest for a validated GitHub release."""
    key_path = Path(public_key_path or PUBLIC_KEY)
    if not trusted_public_key_configured(key_path):
        raise UpdateError("Trusted production public key is not configured")

    assets = release.get("assets")
    if not isinstance(assets, dict):
        raise UpdateError("GitHub release assets are missing")

    manifest_raw = download_release_asset(
        assets.get("manifest.json"), MAX_MANIFEST_DOWNLOAD, opener
    )
    signature_raw = download_release_asset(
        assets.get("manifest.sig"), MAX_SIGNATURE_DOWNLOAD, opener
    )

    if len(signature_raw) != 64:
        raise UpdateError("Invalid Ed25519 signature size")

    with tempfile.TemporaryDirectory(prefix="smbkdv-verify-") as temp:
        directory = Path(temp)
        manifest_path = directory / "manifest.json"
        signature_path = directory / "manifest.sig"
        manifest_path.write_bytes(manifest_raw)
        signature_path.write_bytes(signature_raw)

        manifest = verify_manifest(
            manifest_path, signature_path, key_path
        )

    if manifest.get("version") != release.get("version"):
        raise UpdateError("Manifest version does not match GitHub release")

    archive = manifest.get("archive")
    if not isinstance(archive, dict) or archive.get("file") != "smbkdv-update.tar.gz":
        raise UpdateError("Unexpected update archive filename")

    components = manifest.get("components")
    if (
        not isinstance(components, list)
        or not components
        or any(
            not isinstance(item, str) or item not in ALLOWED_COMPONENTS
            for item in components
        )
        or len(components) != len(set(components))
    ):
        raise UpdateError("Invalid or unsupported update components")

    return manifest



def _read_prepared_plan(state_dir: Path, plan_id: str) -> tuple[Path, dict]:
    """Load a prepared plan without following symlinks."""
    state_dir = Path(state_dir)

    if state_dir.is_symlink() or not state_dir.is_dir():
        raise UpdateError("Updater state directory is unsafe")

    plan_dir = state_dir / plan_id
    if plan_dir.is_symlink() or not plan_dir.is_dir():
        raise UpdateError("Update plan does not exist")

    plan_path = plan_dir / "plan.json"
    if plan_path.is_symlink() or not plan_path.is_file():
        raise UpdateError("Update plan metadata is missing or unsafe")

    try:
        raw = plan_path.read_text(encoding="utf-8")
        if len(raw) > 16384:
            raise UpdateError("Update plan metadata is too large")
        plan = json.loads(raw)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise UpdateError("Update plan metadata is invalid") from exc

    if not isinstance(plan, dict):
        raise UpdateError("Update plan metadata must be an object")

    required = {
        "schema_version", "plan_id", "version", "components",
        "created_at", "expires_at", "status",
    }
    if set(plan) != required:
        raise UpdateError("Unexpected update plan fields")

    if plan["schema_version"] != 1 or plan["plan_id"] != plan_id:
        raise UpdateError("Update plan identity is invalid")

    if not isinstance(plan["version"], str) or not re.fullmatch(
        r"[0-9]+\.[0-9]+\.[0-9]+", plan["version"]
    ):
        raise UpdateError("Update plan version is invalid")

    components = plan["components"]
    if (
        not isinstance(components, list)
        or not components
        or any(not isinstance(item, str) or item not in ALLOWED_COMPONENTS
               for item in components)
        or len(components) != len(set(components))
    ):
        raise UpdateError("Update plan components are invalid")

    if (
        type(plan["created_at"]) is not int
        or type(plan["expires_at"]) is not int
        or plan["expires_at"] <= plan["created_at"]
        or plan["expires_at"] - plan["created_at"] > 1800
    ):
        raise UpdateError("Update plan lifetime is invalid")

    return plan_dir, plan


def _write_plan_status(plan_path: Path, plan: dict, status: str) -> None:
    updated = dict(plan)
    updated["status"] = status
    temporary = plan_path.with_name("plan.json.tmp")

    with temporary.open("x", encoding="utf-8") as stream:
        json.dump(updated, stream, ensure_ascii=False, separators=(",", ":"))
        stream.flush()
        os.fsync(stream.fileno())

    os.chmod(temporary, 0o600)
    os.replace(temporary, plan_path)


def _restart_systemd_services(services: list[str]) -> None:
    import subprocess

    LOGGER.info("Restarting updated services: %s", services)

    allowed = {
        "smbkdv-dashboard.service",
        "smb-manager.service",
        "smb-disk-agent.service",
        "smb-network-agent.service",
        "smb-network-config-agent.service",
    }
    if not services or any(item not in allowed for item in services):
        raise ApplyError("Refusing to restart an unapproved service")

    reload_result = subprocess.run(
        ["/usr/bin/systemctl", "daemon-reload"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    if reload_result.returncode != 0:
        LOGGER.error(
            "systemctl daemon-reload failed: returncode=%s stdout=%r stderr=%r",
            reload_result.returncode,
            reload_result.stdout[-2000:],
            reload_result.stderr[-2000:],
        )
        raise ApplyError("Could not reload systemd unit definitions")

    result = subprocess.run(
        ["/usr/bin/systemctl", "restart", *services],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=90,
        check=False,
    )
    if result.returncode != 0:
        LOGGER.error(
            "systemctl restart failed: returncode=%s stdout=%r stderr=%r",
            result.returncode,
            result.stdout[-2000:],
            result.stderr[-2000:],
        )
        raise ApplyError("Could not restart updated system services")
    LOGGER.info("Updated services restarted successfully")


def _check_updated_services(services: list[str]) -> bool:
    import subprocess
    import urllib.request

    allowed = {
        "smbkdv-dashboard.service",
        "smb-manager.service",
        "smb-disk-agent.service",
        "smb-network-agent.service",
        "smb-network-config-agent.service",
    }
    if not services or any(item not in allowed for item in services):
        return False

    for service in services:
        try:
            result = subprocess.run(
                ["/usr/bin/systemctl", "is-active", "--quiet", service],
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            LOGGER.exception("Could not check service state: %s", service)
            return False
        if result.returncode != 0:
            LOGGER.error(
                "Service is not active after update: %s (returncode=%s)",
                service,
                result.returncode,
            )
            return False
        LOGGER.info("Service is active: %s", service)

    if "smbkdv-dashboard.service" in services:
        deadline = time.monotonic() + 30.0

        while True:
            try:
                request = urllib.request.Request(
                    "http://127.0.0.1/healthz",
                    headers={"Connection": "close"},
                )
                with urllib.request.urlopen(request, timeout=5) as response:
                    body = response.read(64).strip()

                if response.status == 200 and body == b"ok":
                    LOGGER.info("Dashboard health check passed")
                    break

                LOGGER.warning(
                    "Dashboard is not ready yet: HTTP %s, body=%r",
                    response.status,
                    body,
                )
            except Exception as exc:
                LOGGER.warning(
                    "Dashboard HTTP health check is not ready yet: %s",
                    exc,
                )

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                LOGGER.error(
                    "Dashboard did not become healthy within 30 seconds"
                )
                return False

            time.sleep(min(1.0, remaining))

    if "smb-manager.service" in services:
        deadline = time.monotonic() + 30.0

        while True:
            try:
                request = urllib.request.Request(
                    "http://127.0.0.1:8082/",
                    headers={"Connection": "close"},
                )
                with urllib.request.urlopen(request, timeout=5) as response:
                    response.read(64)

                if response.status == 200:
                    LOGGER.info("SMB Manager HTTP health check passed")
                    break

                LOGGER.warning(
                    "SMB Manager is not ready yet: HTTP %s",
                    response.status,
                )
            except Exception as exc:
                LOGGER.warning(
                    "SMB Manager HTTP health check is not ready yet: %s",
                    exc,
                )

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                LOGGER.error(
                    "SMB Manager did not become healthy within 30 seconds"
                )
                return False

            time.sleep(min(1.0, remaining))

    return True


def _recover_previous_self_update(helper: Path, request_path: Path) -> None:
    """Safely finalize any previous helper transaction before creating a new handoff."""
    if request_path.exists() or request_path.is_symlink():
        raise UpdateError("A previous self-update request is still pending")

    result = subprocess.run(
        [str(helper), "recover"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=30,
        check=False,
    )
    if result.returncode:
        detail = (result.stderr or result.stdout or "").strip()[-500:]
        message = "Could not recover previous updater transaction"
        if detail:
            message += ": " + detail
        raise UpdateError(message)

    if request_path.exists() or request_path.is_symlink():
        raise UpdateError("A previous self-update request is still pending")


def install_prepared_update(
    plan_id: str,
    confirm_version: str,
    state_dir: Path = STATE_DIR,
    install_root: Path = Path("/"),
    now=None,
    restart_services=None,
    health_check=None,
    progress_callback=None,
    job_id=None,
) -> dict:
    """Serialize OTA installations and reject concurrent install requests."""
    if not _INSTALL_LOCK.acquire(blocking=False):
        LOGGER.warning(
            "OTA installation request rejected: another installation is running"
        )
        return {
            "ok": False,
            "phase": "install_in_progress",
            "error": "Another OTA installation is already in progress",
            "message": "Wait for the current installation to finish.",
        }

    try:
        return _install_prepared_update_locked(
            plan_id,
            confirm_version,
            state_dir=state_dir,
            install_root=install_root,
            now=now,
            restart_services=restart_services,
            health_check=health_check,
            progress_callback=progress_callback,
            job_id=job_id,
        )
    finally:
        _INSTALL_LOCK.release()


def _install_prepared_update_locked(
    plan_id: str,
    confirm_version: str,
    state_dir: Path = STATE_DIR,
    install_root: Path = Path("/"),
    now=None,
    restart_services=None,
    health_check=None,
    progress_callback=None,
    job_id=None,
) -> dict:
    """Install a verified, unexpired, one-time prepared update."""
    if not isinstance(plan_id, str) or not re.fullmatch(r"[0-9a-f]{32}", plan_id):
        return {"ok": False, "phase": "install_rejected", "error": "Invalid plan ID"}

    if not isinstance(confirm_version, str) or not re.fullmatch(
        r"[0-9]+\.[0-9]+\.[0-9]+", confirm_version
    ):
        return {"ok": False, "phase": "install_rejected", "error": "Invalid confirmation version"}

    plan_path = None
    plan = None
    try:
        plan_dir, plan = _read_prepared_plan(Path(state_dir), plan_id)
        plan_path = plan_dir / "plan.json"
        if plan["status"] != "prepared":
            raise UpdateError("Update plan has already been used")

        current_time = int(time.time() if now is None else now)
        if current_time < plan["created_at"] or current_time >= plan["expires_at"]:
            raise UpdateError("Update plan has expired")

        if confirm_version != plan["version"]:
            raise UpdateError("Confirmation version does not match update plan")

        version_file = Path(install_root) / "etc/smbkdv/version"
        installed_version = _read_installed_version(version_file)
        if _version_tuple(plan["version"]) <= _version_tuple(installed_version):
            raise UpdateError(
                f"Refusing to install {plan['version']}; "
                f"installed version is {installed_version}"
            )

        payload = plan_dir / "payload"
        if payload.is_symlink() or not payload.is_dir():
            raise UpdateError("Prepared update payload is missing or unsafe")

        # Mark the plan before touching installed files. A failed or interrupted
        # installation cannot be replayed using the same confirmation token.
        if progress_callback is not None:
            progress_callback("validating", 10, "Verified update plan and installed version")
        _write_plan_status(plan_path, plan, "installing")

        has_updater = any(
            (Path(current) / name).relative_to(payload).as_posix().startswith("updater/")
            for current, _, names in os.walk(payload, followlinks=False)
            for name in names
        )
        if has_updater and Path(install_root).resolve() == Path("/"):
            if not isinstance(job_id, str) or not JOB_ID_RE.fullmatch(job_id):
                raise UpdateError("A valid install job ID is required for updater self-update")
            helper = Path("/usr/libexec/smbkdv-updater-helper")
            if not helper.is_file() or helper.is_symlink():
                raise UpdateError("Standalone updater helper is not installed")
            request_path = Path(state_dir) / "self-update-request.json"
            request_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            _recover_previous_self_update(helper, request_path)
            request_data = {
                "plan_id": plan_id,
                "job_id": job_id,
                "version": plan["version"],
            }
            with request_path.open("x", encoding="utf-8") as request_stream:
                json.dump(request_data, request_stream, separators=(",", ":"))
                request_stream.write("\n")
                request_stream.flush()
                os.fsync(request_stream.fileno())
            os.chmod(request_path, 0o600)
            _update_job(
                state_dir, job_id, status="running",
                phase="self_update_handoff", progress=20,
                message="Handing updater replacement to isolated helper",
            )
            result = subprocess.run(
                [
                    "systemctl", "start", "--no-block",
                    "smbkdv-updater-self-update.service",
                ],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, timeout=15, check=False,
            )
            if result.returncode:
                request_path.unlink(missing_ok=True)
                raise UpdateError(
                    "Could not hand off updater self-update: "
                    + (result.stderr or "").strip()[-500:]
                )
            return {
                "ok": True, "phase": "handed_off", "version": plan["version"],
                "message": "Updater self-update handed off to the isolated helper.",
            }

        backup_root = Path(state_dir) / "backups"
        backup_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if backup_root.is_symlink():
            raise UpdateError("Backup root must not be a symlink")

        backup_dir = backup_root / plan_id
        if backup_dir.exists() or backup_dir.is_symlink():
            raise UpdateError("Backup directory already exists")

        services = apply_update(
            payload,
            Path(install_root),
            backup_dir,
            restart_services=restart_services or _restart_systemd_services,
            health_check=health_check or (
                lambda: _check_updated_services(
                    _services_for_payload(payload)
                )
            ),
            allow_backup_inside_root=Path(install_root).resolve() == Path("/"),
            commit_callback=lambda: _write_installed_version(
                version_file, plan["version"]
            ),
            progress_callback=progress_callback,
        )

        _write_plan_status(plan_path, plan, "installed")
        return {
            "ok": True,
            "phase": "installed",
            "version": plan["version"],
            "services": services,
            "message": "Update installed and health checks passed.",
        }

    except Exception as exc:
        if isinstance(exc, UpdateError):
            LOGGER.warning(
                "OTA installation rejected (plan_id=%s, version=%s): %s",
                plan_id,
                plan.get("version") if isinstance(plan, dict) else None,
                exc,
            )
        else:
            LOGGER.exception(
                "OTA installation failed (plan_id=%s, version=%s)",
                plan_id,
                plan.get("version") if isinstance(plan, dict) else None,
            )
        if plan_path is not None and plan is not None:
            try:
                current = json.loads(plan_path.read_text(encoding="utf-8"))
                if isinstance(current, dict) and current.get("status") == "installing":
                    _write_plan_status(plan_path, current, "failed")
            except Exception:
                pass

        return {
            "ok": False,
            "phase": "install_failed",
            "error": str(exc),
            "message": "Installation failed. The update plan cannot be reused.",
        }



def _job_directory(state_dir: Path, job_id: str) -> Path:
    if not isinstance(job_id, str) or not JOB_ID_RE.fullmatch(job_id):
        raise UpdateError("Invalid update job ID")
    root = Path(state_dir)
    if root.is_symlink() or not root.is_dir():
        raise UpdateError("Updater state directory is unsafe")
    jobs = root / "jobs"
    if jobs.is_symlink():
        raise UpdateError("Update jobs directory is unsafe")
    jobs.mkdir(mode=0o700, exist_ok=True)
    os.chmod(jobs, 0o700)
    directory = jobs / job_id
    if directory.is_symlink():
        raise UpdateError("Update job directory is unsafe")
    return directory


def _write_job(job_dir: Path, job: dict) -> None:
    path = job_dir / "job.json"
    if path.is_symlink():
        raise UpdateError("Update job metadata is unsafe")
    temporary = job_dir / "job.json.tmp"
    temporary.unlink(missing_ok=True)
    with temporary.open("x", encoding="utf-8") as stream:
        json.dump(job, stream, ensure_ascii=False, separators=(",", ":"))
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def get_install_job(job_id: str, state_dir: Path = STATE_DIR) -> dict:
    """Return one durable OTA job record."""
    try:
        directory = _job_directory(Path(state_dir), job_id)
        path = directory / "job.json"
        if path.is_symlink() or not path.is_file():
            raise UpdateError("Update job does not exist")
        raw = path.read_text(encoding="utf-8")
        if len(raw) > 32768:
            raise UpdateError("Update job metadata is too large")
        job = json.loads(raw)
        if not isinstance(job, dict) or job.get("job_id") != job_id:
            raise UpdateError("Update job metadata is invalid")
        return {"ok": True, **job}
    except (OSError, UnicodeError, json.JSONDecodeError, UpdateError) as exc:
        return {"ok": False, "phase": "job_not_found", "error": str(exc)}


def _update_job(state_dir: Path, job_id: str, **changes) -> None:
    directory = _job_directory(state_dir, job_id)
    path = directory / "job.json"
    job = json.loads(path.read_text(encoding="utf-8"))
    job.update(changes)
    job["updated_at"] = int(time.time())
    _write_job(directory, job)


def _run_install_job(
    job_id: str, plan_id: str, version: str, state_dir: Path,
    install_root: Path,
) -> None:
    def progress(phase: str, percent: int, message: str) -> None:
        _update_job(
            state_dir, job_id, status="running", phase=phase,
            progress=percent, message=message,
        )

    try:
        _update_job(
            state_dir, job_id, status="running", phase="starting",
            progress=5, message="Starting verified OTA installation",
        )
        result = install_prepared_update(
            plan_id, version, state_dir=state_dir, install_root=install_root,
            progress_callback=progress, job_id=job_id,
        )
        if result.get("ok") is True and result.get("phase") == "handed_off":
            return
        if result.get("ok") is True and result.get("phase") == "installed":
            _update_job(
                state_dir, job_id, status="succeeded", phase="installed",
                progress=100, message=result.get("message", "Update installed"),
                result=result, error=None, finished_at=int(time.time()),
            )
        else:
            _update_job(
                state_dir, job_id, status="failed", phase=result.get("phase", "install_failed"),
                progress=100, message=result.get("message", "Update failed"),
                result=result, error=result.get("error", "Installation failed"),
                finished_at=int(time.time()),
            )
    except Exception as exc:
        LOGGER.exception("OTA background job failed (job_id=%s)", job_id)
        try:
            _update_job(
                state_dir, job_id, status="failed", phase="worker_failed",
                progress=100, message="Updater worker failed",
                error=str(exc), finished_at=int(time.time()),
            )
        except Exception:
            LOGGER.exception("Could not persist OTA job failure (job_id=%s)", job_id)


def start_install_job(
    plan_id: str, confirm_version: str,
    state_dir: Path = STATE_DIR, install_root: Path = Path("/"),
) -> dict:
    """Queue an installation and return immediately, independent of dashboard lifetime."""
    if not isinstance(plan_id, str) or not re.fullmatch(r"[0-9a-f]{32}", plan_id):
        return {"ok": False, "phase": "install_rejected", "error": "Invalid plan ID"}
    if not isinstance(confirm_version, str) or not VERSION_RE.fullmatch(confirm_version):
        return {"ok": False, "phase": "install_rejected", "error": "Invalid confirmation version"}

    state_dir = Path(state_dir)
    try:
        jobs_dir = state_dir / "jobs"
        if state_dir.is_symlink():
            raise UpdateError("Updater state directory is unsafe")
        state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        if jobs_dir.is_symlink():
            raise UpdateError("Update jobs directory is unsafe")
        jobs_dir.mkdir(mode=0o700, exist_ok=True)
        os.chmod(jobs_dir, 0o700)
        with _JOB_LOCK:
            for path in jobs_dir.iterdir():
                if path.is_symlink() or not path.is_dir():
                    continue
                metadata = path / "job.json"
                if not metadata.is_file() or metadata.is_symlink():
                    continue
                try:
                    existing = json.loads(metadata.read_text(encoding="utf-8"))
                except (OSError, UnicodeError, json.JSONDecodeError):
                    continue
                if isinstance(existing, dict) and existing.get("status") in {"queued", "running"}:
                    return {
                        "ok": False, "phase": "install_in_progress",
                        "job_id": existing.get("job_id"),
                        "error": "Another OTA installation is already in progress",
                    }

            job_id = secrets.token_hex(16)
            job_dir = jobs_dir / job_id
            job_dir.mkdir(mode=0o700)
            now = int(time.time())
            _write_job(job_dir, {
                "job_id": job_id, "plan_id": plan_id, "version": confirm_version,
                "status": "queued", "phase": "queued", "progress": 0,
                "message": "Installation queued", "error": None, "result": None,
                "created_at": now, "updated_at": now, "finished_at": None,
            })
            worker = threading.Thread(
                target=_run_install_job,
                args=(job_id, plan_id, confirm_version, state_dir, Path(install_root)),
                name=f"smbkdv-ota-{job_id[:8]}", daemon=True,
            )
            worker.start()
        return {
            "ok": True, "phase": "queued", "job_id": job_id,
            "status": "queued", "progress": 0,
            "message": "Installation accepted and running in the updater service.",
        }
    except Exception as exc:
        LOGGER.exception("Could not queue OTA installation")
        return {"ok": False, "phase": "queue_failed", "error": str(exc)}


def _recover_interrupted_jobs(state_dir: Path = STATE_DIR) -> None:
    """Mark jobs interrupted by an updater restart; never replay an install implicitly."""
    jobs_dir = Path(state_dir) / "jobs"
    if jobs_dir.is_symlink() or not jobs_dir.is_dir():
        return
    for directory in jobs_dir.iterdir():
        if directory.is_symlink() or not directory.is_dir():
            continue
        path = directory / "job.json"
        if path.is_symlink() or not path.is_file():
            continue
        try:
            job = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(job, dict) and job.get("status") in {"queued", "running"}:
                job.update({
                    "status": "failed", "phase": "interrupted",
                    "progress": 100,
                    "message": "Updater restarted during installation; automatic replay was prevented.",
                    "error": "Installation was interrupted by an updater restart. Verify service and file state before retrying.",
                    "finished_at": int(time.time()), "updated_at": int(time.time()),
                })
                _write_job(directory, job)
        except (OSError, UnicodeError, json.JSONDecodeError):
            LOGGER.exception("Could not recover interrupted OTA job: %s", directory.name)



def _services_for_payload(payload: Path) -> list[str]:
    services = set()
    prefixes = (
        ("dashboard/", "smbkdv-dashboard.service"),
        ("smb-manager/", "smb-manager.service"),
        ("disk-agent/", "smb-disk-agent.service"),
        ("network-agent/", "smb-network-agent.service"),
        ("network-config-agent/", "smb-network-config-agent.service"),
    )

    for current, _, names in os.walk(payload, followlinks=False):
        for name in names:
            relative = (Path(current) / name).relative_to(payload).as_posix()
            for prefix, service in prefixes:
                if relative.startswith(prefix):
                    services.add(service)
                    break

    return sorted(services)


def trusted_public_key_configured(public_key_path=None) -> bool:
    """Return true only for a regular, readable Ed25519 public key."""
    key_path = Path(public_key_path or PUBLIC_KEY)

    try:
        if not stat.S_ISREG(key_path.lstat().st_mode):
            return False

        result = subprocess.run(
            [
                "openssl", "pkey", "-pubin",
                "-in", str(key_path), "-text_pub", "-noout",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
            check=False,
        )
        return (
            result.returncode == 0
            and "ED25519 Public-Key:" in result.stdout
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return False


def get_status(public_key_path=None, *, version_file=VERSION_FILE) -> dict:
    key_configured = trusted_public_key_configured(public_key_path)
    try:
        installed_version = _read_installed_version(version_file)
    except UpdateError:
        installed_version = None

    return {
        "ok": True,
        "service": "smbkdv-updater",
        "engine": "installed",
        "phase": "key_configured" if key_configured else "not_configured",
        "trusted_key_configured": key_configured,
        "updates_enabled": key_configured,
        "installed_version": installed_version,
        "version_known": installed_version is not None,
        "message": (
            "Trusted Ed25519 production key is configured"
            if key_configured
            else "A valid production Ed25519 public key is not configured"
        ),
    }


def handle_action(
    action: str,
    release_fetcher=None,
    release_verifier=None,
    asset_downloader=None,
    state_dir=None,
    plan_id_factory=None,
    plan_id=None,
    confirm_version=None,
    install_function=None,
    install_root=Path("/"),
    restart_services=None,
    health_check=None,
) -> dict:
    """Handle one allowlisted updater action."""
    if action == "status":
        return get_status(
            version_file=Path(install_root) / "etc/smbkdv/version"
        )

    if action == "job_status":
        return get_install_job(plan_id, state_dir or STATE_DIR)

    if action == "install":
        if install_function is not None:
            return install_function(
                plan_id, confirm_version,
                state_dir=state_dir or STATE_DIR, install_root=install_root,
                restart_services=restart_services, health_check=health_check,
            )
        return start_install_job(
            plan_id, confirm_version, state_dir or STATE_DIR, install_root
        )

    if action not in {"check", "prepare"}:
        return {"ok": False, "error": "unsupported action"}

    fetch = release_fetcher or fetch_latest_release
    verify = release_verifier or verify_latest_release

    try:
        release = fetch()
        manifest = verify(release)
    except Exception as exc:
        return {
            "ok": False,
            "phase": "verification_failed",
            "verified": False,
            "installable": False,
            "error": str(exc),
        }

    version_file = Path(install_root) / "etc/smbkdv/version"
    try:
        installed_version = _read_installed_version(version_file)
        latest_version = release["version"]
        latest_tuple = _version_tuple(latest_version)
        installed_tuple = _version_tuple(installed_version)
    except (UpdateError, KeyError, TypeError) as exc:
        return {
            "ok": True,
            "phase": "version_unknown",
            "latest_version": release.get("version"),
            "latest_tag": release.get("tag"),
            "components": manifest.get("components", []),
            "installed_version": None,
            "version_known": False,
            "update_available": None,
            "verified": True,
            "installable": False,
            "message": f"Release verified, but installed version is unknown: {exc}",
        }

    if latest_tuple <= installed_tuple:
        return {
            "ok": True,
            "phase": "up_to_date",
            "latest_version": latest_version,
            "latest_tag": release["tag"],
            "installed_version": installed_version,
            "version_known": True,
            "update_available": False,
            "components": manifest["components"],
            "verified": True,
            "installable": False,
            "message": "SMBKDV OS is up to date; no newer release is available.",
        }

    if action == "prepare":
        try:
            prepared = prepare_update(
                release,
                manifest,
                state_dir or STATE_DIR,
                asset_downloader=asset_downloader,
                plan_id_factory=plan_id_factory,
            )
            prepared["installed_version"] = installed_version
            prepared["version_known"] = True
            prepared["update_available"] = True
            return prepared
        except Exception as exc:
            return {
                "ok": False,
                "phase": "prepare_failed",
                "verified": True,
                "installable": False,
                "error": str(exc),
            }

    return {
        "ok": True,
        "phase": "update_available",
        "latest_version": latest_version,
        "latest_tag": release["tag"],
        "installed_version": installed_version,
        "version_known": True,
        "update_available": True,
        "components": manifest["components"],
        "verified": True,
        "installable": True,
        "message": "A newer signed SMBKDV OS release is available.",
    }


class RequestHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        self.connection.settimeout(5.0)
        raw = self.rfile.readline(MAX_REQUEST_SIZE + 1)

        try:
            request = parse_request(raw)
        except ValueError as exc:
            self._reply({"ok": False, "error": str(exc)})
            return

        self._reply(
            handle_action(
                request["action"],
                plan_id=request.get("plan_id", request.get("job_id")),
                confirm_version=request.get("confirm_version"),
            )
        )

    def _reply(self, result: dict) -> None:
        payload = json.dumps(result, ensure_ascii=False).encode("utf-8") + bytes([10])
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            LOGGER.warning("Client disconnected before updater response was sent")


class UnixServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    allow_reuse_address = False


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    SOCKET_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    STATE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    _recover_interrupted_jobs(STATE_DIR)

    if SOCKET_PATH.exists() or SOCKET_PATH.is_symlink():
        info = SOCKET_PATH.lstat()
        if not stat.S_ISSOCK(info.st_mode):
            raise RuntimeError("Refusing to replace a non-socket path")
        SOCKET_PATH.unlink()

    old_umask = os.umask(0o177)
    try:
        server = UnixServer(str(SOCKET_PATH), RequestHandler)
    finally:
        os.umask(old_umask)

    os.chmod(SOCKET_PATH, 0o600)

    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()
        if SOCKET_PATH.is_socket():
            SOCKET_PATH.unlink()


if __name__ == "__main__":
    main()
