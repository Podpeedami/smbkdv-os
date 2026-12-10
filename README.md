# SMBKDV OS

Debian 13 based appliance OS for SMB Manager KDV.

The goal is a bootable installer ISO for Proxmox and physical x86_64 systems. The installed system keeps the proven architecture:

- Debian runs directly on the VM or host.
- SMB Manager runs in an unprivileged Docker container.
- The disk agent runs as a restricted host-side systemd service.
- Managed data disks are mounted below `/mnt/smb-manager/<filesystem-uuid>`.
- Data disks are never formatted automatically during OS installation.

## Project status

**Early development.** A first GTK 3 disk-selection frontend is available under `installer/gui/`. The current bootable ISO still uses Debian Installer; the GTK frontend is not yet wired into the boot process.

The next milestone is to move to a Debian live installer environment that boots directly into the custom GTK interface. The GTK frontend currently inventories disks and blocks obvious unsafe targets; it does not partition or format disks yet. The installer must never silently select or format a data disk.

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

