# OTA updater bootstrap

## Purpose

This is a one-time migration for installations whose older OTA updater cannot update its own implementation. It enables subsequent signed OTA updates of SMB Manager without reinstalling Debian.

## Security

- Obtain the bootstrap package from a trusted project release.
- Verify the bootstrap script SHA-256 before executing it.
- The script verifies manifest.sig using /etc/smbkdv/ota-public.pem.
- Every package file is checked against the signed manifest.
- Never store the OTA private signing key in this repository or on the target.

## Files installed

- /opt/smbkdv-updater/updater/apply.py
- /opt/smbkdv-updater/updater/daemon.py
- /etc/systemd/system/smbkdv-updater.service

The systemd unit grants write access to /opt/smb-manager for future OTA updates.

## Backup and rollback

Before replacement, the script creates a timestamped backup under /var/lib/smbkdv-updater/bootstrap-backups/.

It restarts the updater and checks its Unix socket, trusted key configuration, service state, and SMB Manager HTTP endpoint. If installation or health checks fail, it restores the previous files and restarts the old updater.

Do not remove the backup until the updated system has been verified.
