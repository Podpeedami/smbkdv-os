# SMBKDV OS

Debian 13 based NAS appliance for SMB Manager KDV, designed for Proxmox and physical x86_64 systems.

## Architecture

- Debian runs directly on the VM or host.
- SMB Manager runs natively as `smb-manager.service` on localhost port `8082`, behind the main dashboard; Samba runs as the host `smbd.service`.
- The host disk agent runs as a restricted systemd service.
- Managed data disks are mounted below `/mnt/smb-manager/<filesystem-uuid>`.
- Additional data disks are never formatted automatically during OS installation or first boot.

## Project status

**Experimental development.** The Debian 13 Live ISO boots into the SMBKDV GTK installer. The integrated installer partitions only the explicitly selected system disk, installs Debian and GRUB, then installs Docker Engine, the host disk agent, native Samba, SMB Manager and the SMBKDV OS dashboard into the target system before the first reboot. A single GTK progress bar reports percentage and the current installation stage; services are enabled for their first normal system boot.

The installer is destructive only after explicit exact-device-path confirmation and root-side disk identity revalidation. The ISO remains experimental until disposable Proxmox VM acceptance tests cover BIOS and UEFI, first-boot provisioning, and an unchanged second data disk. Do not use experimental builds on systems containing valuable data.

## Web dashboard

The SMBKDV OS web dashboard is served on TCP port `80` (open `http://<server-ip>/`). Sign in with the Linux administrator password entered during installation. A separate random API token is generated and stored root-only; the password itself is never used as a bearer token.

Current modules:

- Overview: hostname, Debian version, uptime, load, memory, network addresses, disks, filesystems, system services and optional Docker containers.
- Storage: storage usage and disk inventory. Preparing a new, empty, non-removable disk is available only after exact `FORMAT /dev/...` confirmation; the host disk agent revalidates the device serial, size, major/minor identity, mounts, swap and system-disk protection.
- SMB: create and remove shares, create and remove users and groups, change user passwords, add group members, and assign user/group RO or RW access. Removing a share does not delete its files.
- Services: inspect, start, stop and restart SMB Manager, Samba, disk agent and dashboard systemd units.
- Docker: inspect containers and explicitly start, stop or restart a listed container.
- Network, updates and logs: read-only interface inventory, simulated APT update count, and recent journal entries.

Disk reformatting of existing managed filesystems, arbitrary shell access, general network configuration and package installation are not exposed. Disk preparation is never automatic. The dashboard is intended for a trusted LAN and must not be exposed directly to the public Internet.

## Hardware / VM baseline

- Debian 13 (Trixie), amd64.
- Proxmox VE or compatible x86_64 hardware.
- At least 2 CPU cores and 2 GB RAM (4 GB recommended).
- At least one system disk; optional separate data disks.
- Network access during installation and first-boot setup.

## Repository layout

- `installer/gui/` — GTK installer frontend and disk inventory.
- `installer/backend/` — disk safety checks and Debian installation executor.
- `installer/live-build/` — Debian Live packages and graphical-session configuration.
- `installer/build-live-iso.sh` — reproducible Live ISO build entry point.
- `scripts/` — host provisioning helpers and maintenance scripts.
- `systemd/` — host-side service units.
- `web/` — read-only web dashboard and tests.
- `.github/workflows/` — CI build and test workflow.

## Installation guide

See [docs/install.md](docs/install.md) for the experimental installer workflow and required Proxmox BIOS/UEFI acceptance checks.
