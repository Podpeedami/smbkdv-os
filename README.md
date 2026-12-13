# SMBKDV OS

Debian 13 based appliance OS for SMB Manager KDV.

The goal is a bootable installer ISO for Proxmox and physical x86_64 systems. The installed system keeps the proven architecture:

- Debian runs directly on the VM or host.
- SMB Manager runs in an unprivileged Docker container.
- The disk agent runs as a restricted host-side systemd service.
- Managed data disks are mounted below `/mnt/smb-manager/<filesystem-uuid>`.
- Data disks are never formatted automatically during OS installation.

## Project status

**Early development.** The installer is transitioning from Debian Installer to a Debian Live environment that starts the SMBKDV GTK interface automatically.

The live image contains a minimal X11/Openbox session, LightDM autologin, a read-only disk inventory/preflight service, and a separate typed root-owned install executor. The GUI requires the operator to select a target disk, review its identity and partition plan, and type the exact device path before destructive work. The executor revalidates the target before each stage, partitions only that disk, installs Debian 13 and GRUB, then enables a first-boot service that installs Docker, the host disk agent, and SMB Manager. Additional disks and the Live medium must remain untouched.

## Web dashboard (first module)\n\nThe installed system includes a read-only SMBKDV OS dashboard on TCP port `8080`. It uses the same administrator token as SMB Manager and reports host uptime, memory, load, network addresses, disks, system services, and Docker containers. The initial dashboard does not expose disk formatting, service control, shell access, or configuration writes. SMB Manager remains available on TCP port `8082`.\n\n## Planned installation\n
1. Boot the VM from the SMBKDV OS live ISO.
2. The SMBKDV graphical installer opens and displays available disks.
3. Select and explicitly confirm the intended system disk.
4. The future installation backend will independently revalidate the disk identity before any destructive operation.
5. Install Debian and SMBKDV host components, then reboot into the installed system.

## Hardware / VM baseline

- Debian 13 (Trixie), amd64
- Proxmox VE or compatible x86_64 hardware
- At least 2 CPU cores and 2 GB RAM (4 GB recommended)
- One system disk; optional separate data disks
- Network access during installation and first-boot setup

## Safety

The installer is destructive only after explicit exact-path confirmation and root-side identity revalidation. The ISO and backend are experimental until disposable BIOS/UEFI VM tests verify the system disk install, reboot, first-boot provisioning, and unchanged second data disk. Additional data disks must remain untouched throughout installation and first boot.

## Repository layout

- `installer/gui/` — GTK installer frontend and read-only disk inventory
- `installer/live-build/` — Debian Live packages and graphical-session configuration
- `installer/build-live-iso.sh` — reproducible live ISO build entry point
- `scripts/` — first-boot and post-install setup
- `systemd/` — host-side service units
- `.github/workflows/` — CI build and test workflow

## Installation guide

See [docs/install.md](docs/install.md) for the experimental installer workflow and the required Proxmox BIOS/UEFI acceptance checks.
