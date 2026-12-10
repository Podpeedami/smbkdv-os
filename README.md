# SMBKDV OS

Debian 13 based appliance OS for SMB Manager KDV.

The goal is a bootable installer ISO for Proxmox and physical x86_64 systems. The installed system keeps the proven architecture:

- Debian runs directly on the VM or host.
- SMB Manager runs in an unprivileged Docker container.
- The disk agent runs as a restricted host-side systemd service.
- Managed data disks are mounted below `/mnt/smb-manager/<filesystem-uuid>`.
- Data disks are never formatted automatically during OS installation.

## Project status

**Early development — no installable ISO is published yet.**

The first milestone is a reproducible Debian 13 installer ISO with an interactive Debian partitioning step and an automated SMBKDV post-install setup. The installer must never silently select or format a data disk.

## Planned installation

1. Boot the VM from the SMBKDV OS ISO.
2. Complete Debian installation and explicitly select the system disk in Debian Installer.
3. Reboot into the installed Debian system.
4. Run the SMBKDV first-boot setup to install Docker, deploy SMB Manager, and install the host disk agent.
5. Open the web interface and prepare additional data disks there when needed.

## Hardware / VM baseline

- Debian 13 (Trixie), amd64
- Proxmox VE or compatible x86_64 hardware
- At least 2 CPU cores and 2 GB RAM (4 GB recommended)
- One system disk; optional separate data disks
- Network access during installation and first-boot setup

## Safety

The installer only partitions the system disk selected interactively in Debian Installer. Additional disks are not touched. Disk preparation and reformatting remain explicit, separately confirmed operations in the SMB Manager web interface.

## Repository layout

- `installer/` — Debian Installer preseed and ISO customization
- `scripts/` — first-boot and post-install setup
- `systemd/` — host-side service units
- `.github/workflows/` — reproducible ISO build and release

