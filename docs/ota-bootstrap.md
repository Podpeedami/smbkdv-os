# OTA updater bootstrap

## Purpose

This one-time migration upgrades installations whose legacy OTA helper rejects files needed by the current updater. It is intended for systems currently on SMBKDV OS 0.1.17 and does not reinstall Debian or touch data disks.

The bootstrap package installs the current updater apply module, daemon, self-update helper, and updater systemd unit. Updating the self-update helper is essential: it is the component that validates OTA archive paths.

## Run the bootstrap

After the matching bootstrap package has been published as a GitHub Release asset, download it over HTTPS and extract it into the fixed staging directory:

```bash
VERSION=0.1.23
PACKAGE="smbkdv-bootstrap-${VERSION}.tar.gz"
URL="https://github.com/Podpeedami/smbkdv-os/releases/download/v${VERSION}/${PACKAGE}"

sudo install -d -o root -g root -m 0700 /opt/smbkdv-bootstrap
curl --fail --location --show-error "$URL" --output "/tmp/${PACKAGE}"
sudo python3 - <<'PY'
import tarfile
from pathlib import Path

archive = Path("/tmp/smbkdv-bootstrap-0.1.23.tar.gz")
destination = Path("/opt/smbkdv-bootstrap")
expected = {
    "bootstrap.py",
    "manifest.json",
    "manifest.sig",
    "updater/apply.py",
    "updater/daemon.py",
    "updater/self_update_helper.py",
    "systemd/smbkdv-updater.service",
}
with tarfile.open(archive, "r:gz") as package:
    members = package.getmembers()
    if {member.name for member in members} != expected:
        raise SystemExit("Unexpected bootstrap package contents")
    if any(not member.isfile() for member in members):
        raise SystemExit("Bootstrap package may contain only regular files")
    package.extractall(destination, filter="data")
print("Bootstrap package safely extracted")
PY
```

Verify the Ed25519 signature with the already trusted production key before running the bootstrap script:

```bash
sudo openssl pkeyutl -verify -pubin \
  -inkey /etc/smbkdv/ota-public.pem -rawin \
  -in /opt/smbkdv-bootstrap/manifest.json \
  -sigfile /opt/smbkdv-bootstrap/manifest.sig

sudo python3 /opt/smbkdv-bootstrap/bootstrap.py
```

The script independently repeats the signature check and validates the SHA256 digest of every included file before replacing anything. Do not run it if signature verification fails.

## Files installed

- `/opt/smbkdv-updater/updater/apply.py`
- `/opt/smbkdv-updater/updater/daemon.py`
- `/usr/libexec/smbkdv-updater-helper`
- `/etc/systemd/system/smbkdv-updater.service`

The self-update helper is installed executable. The systemd unit includes the write permissions required by later signed OTA updates.

## Backup and rollback

Before replacement, the script creates a timestamped backup under `/var/lib/smbkdv-updater/bootstrap-backups/`. It writes each target atomically, reloads systemd, restarts the updater, and checks its Unix socket, trusted-key state, service state, and SMB Manager HTTP endpoint.

If installation or any health check fails, the script restores the previous files (and removes files that did not previously exist), reloads systemd, and attempts to restart the previous updater. Keep the backup until the system has been verified and a normal OTA update has completed successfully.

The bootstrap does not modify the SMBKDV installed-version marker. After it succeeds, return to the dashboard, check for updates, and prepare the regular signed OTA release. Do not start installation until the bootstrap reports success.
