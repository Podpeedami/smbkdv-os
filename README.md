# SMBKDV OS

**Debian 13 based NAS operating system for SMB Manager KDV.**

SMBKDV OS is a NAS appliance for Proxmox VE virtual machines and compatible x86_64 hardware. It combines a graphical installer, native Samba and SMB Manager services, disk and network management agents, and a web-based administration dashboard.

> **Project status: Experimental.** Installation partitions the explicitly selected system disk and destroys its existing contents. Test only in a disposable VM. Do not use experimental builds on systems containing valuable data.

## Features

- Debian 13 (Trixie), amd64.
- GTK installer with disk selection, installation stages, progress and logs.
- Native installation of system components before the first reboot.
- Samba and SMB Manager services.
- Web-based administration dashboard.
- Disk inventory, storage monitoring and guarded preparation of additional disks.
- Network interface, route and DNS discovery.
- DHCP and static IPv4 configuration with transaction-based rollback.
- systemd integration for application and management services.

## Architecture

SMBKDV OS runs directly on Debian. Core components are installed into the target system by the graphical installer.

| Component | Description |
|---|---|
| GTK installer | System-disk selection, installation configuration and progress reporting |
| SMB Manager | Native SMB management application |
| Samba | Host-level SMB/CIFS file sharing |
| Disk agent | Disk inventory, validation and storage management |
| Network agent | Network interface, address, route and DNS discovery |
| Network config agent | Network configuration transactions and automatic rollback |
| Web dashboard | Browser-based administration |
| Docker Engine | Installed runtime for supported container workloads |

SMB Manager runs as `smb-manager.service`; its API is available locally on port `8082`. The main administration dashboard is served on TCP port `80`.

Managed data disks are mounted below:

`/mnt/smb-manager/<filesystem-uuid>`

Additional data disks are not automatically formatted during installation or first boot.

## Installation

See [docs/install.md](docs/install.md) for the installation guide and Proxmox acceptance checklist.

### Installation overview

1. Boot the Debian 13 Live ISO.
2. Select the intended operating-system disk.
3. Review the disk identity and partition plan.
4. Configure the administrator account, hostname, timezone and locale.
5. Confirm the selected system disk.
6. Monitor installation progress and logs.
7. Remove the installation ISO and reboot.

The installer installs Debian and the required application, disk-management, network-management and systemd components before reporting success.

Only the explicitly selected system disk is partitioned. Additional data disks must remain untouched.

### Disk safety

The installer requires explicit disk selection and confirmation, then revalidates the target device identity before destructive operations.

Preparing an additional disk from the dashboard also requires explicit confirmation. The disk agent checks device identity and protects mounted, active and system disks.

Never assume that a disk is safe to erase based only on its device name.

## Web dashboard

Open the dashboard at:

`http://<server-ip>/`

Sign in using the Linux administrator password configured during installation. A separate API token is generated and stored with root-only permissions; the administrator password is not used as a bearer token.

The dashboard provides:

- **Overview** — host information, uptime, load, memory, network addresses, disks, filesystems and services.
- **Storage and disks** — storage usage, disk inventory and guarded preparation of additional disks.
- **SMB** — manage shares, users, groups, passwords and read-only/read-write access. Removing a share does not delete its files.
- **Services** — inspect and control supported systemd services.
- **Network** — inspect interfaces, addresses, gateways and DNS; configure DHCP or static IPv4 settings.
- **Updates** — preview available Debian package updates using `apt-get -s upgrade`. Installing updates from the dashboard is not yet supported.
- **Logs** — inspect recent system journal entries.

Network changes use a transaction-based process. After applying a configuration, the system allows 90 seconds to confirm it. If confirmation does not arrive, the previous configuration is restored automatically. The dashboard warns that the connection may be interrupted during this process.

The dashboard is intended for a trusted local network. Do not expose it directly to the public Internet.

## Hardware and virtual-machine testing

Recommended test configuration:

- Debian 13 compatible x86_64 system.
- Proxmox VE or a compatible virtualization platform.
- At least 2 CPU cores; 4 GB RAM recommended.
- A dedicated system disk (20 GB or larger recommended).
- A separate disposable data disk for disk-preservation tests.
- Network access to Debian package repositories during installation.

Test both SeaBIOS and OVMF/UEFI configurations. Verify first boot and confirm that the separate data disk's partition table, filesystem signatures and contents remain unchanged.

## Repository layout

| Path | Description |
|---|---|
| `installer/gui/` | GTK installer frontend |
| `installer/backend/` | Installation logic, disk safety and provisioning |
| `installer/live-build/` | Debian Live configuration |
| `installer/build-live-iso.sh` | Live ISO build script |
| `network-agent/` | Network information agent |
| `network-config-agent/` | Network configuration and rollback |
| `systemd/` | Host systemd service units |
| `web/` | Web dashboard and tests |
| `vendor/smb-manager/` | Integrated SMB Manager source |
| `branding/` | Project logos and visual assets |
| `.github/workflows/` | CI and ISO build workflows |

## Development and tests

Run the test suites from the repository root:

```bash
python3 -m unittest discover -s installer/backend -p 'test_*.py' -v
python3 -m unittest discover -s network-agent -p 'test_*.py' -v
python3 -m unittest discover -s network-config-agent -p 'test_*.py' -v
```

Check Python syntax:

```bash
python3 -m compileall -q installer network-agent network-config-agent vendor/smb-manager
```

## Releases

Published releases and ISO assets are available on the [GitHub Releases page](https://github.com/Podpeedami/smbkdv-os/releases).

Always verify the SHA256 checksum of a downloaded ISO before installation.

## OTA updates

SMBKDV OS includes an OTA updater for distributing updates to supported SMBKDV OS components independently of Debian package updates.

The updater is managed by `smbkdv-updater.service` and communicates with the dashboard through a restricted local Unix socket.

### Update process

The dashboard provides three operations:

1. **Check** — check available SMBKDV OS releases.
2. **Prepare** — download the release manifest, signature and update archive; verify them before staging.
3. **Install** — explicitly confirm and install the prepared update.

### Update security

- Release manifests are signed using Ed25519.
- The installed system verifies signatures using its trusted public key.
- The update archive is checked against the SHA-256 digest in the signed manifest.
- Archive extraction and installation paths are validated.
- Existing files are backed up before replacement.
- Updated services and dashboard health are checked after installation.
- Rollback handling is provided for failed installations or health checks.

The OTA signing private key is not stored in the repository.

### Publishing OTA releases

The `.github/workflows/publish-ota.yml` workflow publishes OTA packages when a `v*` tag is pushed. The tag must use `vMAJOR.MINOR.PATCH` and match the repository's `VERSION` file.

The workflow uses the GitHub Actions secret `OTA_SIGNING_PRIVATE_KEY` and variable `OTA_PUBLIC_KEY_PEM`.

Each release contains:

- `manifest.json` — update metadata and archive digest.
- `manifest.sig` — Ed25519 signature.
- `smbkdv-update.tar.gz` — update archive.

The separate `.github/workflows/validate-ota-keys.yml` workflow validates the configured signing key pair.

### OTA and Debian updates are separate

OTA updates deliver supported SMBKDV OS components. Debian package updates are separate. The dashboard can preview available Debian package updates using `apt-get -s upgrade`, but installing them from the dashboard is not currently supported.

### One-time updater bootstrap

Some older installations require a one-time updater bootstrap before they can
receive updates that modify SMB Manager. See [OTA updater bootstrap](docs/ota-bootstrap.md)
for its scope, verification, backup, and rollback behavior.
