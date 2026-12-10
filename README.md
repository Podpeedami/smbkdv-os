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

The live image contains a minimal X11/Openbox session, LightDM autologin for the dedicated live user, and the GTK disk-selection frontend. The frontend inventories disks and blocks obvious unsafe targets. It does **not** partition, format, install Debian, or write to disks yet. This first live-image milestone is intended to validate boot and UI behavior in Proxmox before adding the installation backend.

## Planned installation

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

The current graphical frontend is read-only. It does not modify any disk. The future backend must require explicit confirmation and independently revalidate the selected device. Additional data disks must remain untouched throughout installation and first boot.

## Repository layout

- `installer/gui/` — GTK installer frontend and read-only disk inventory
- `installer/live-build/` — Debian Live packages and graphical-session configuration
- `installer/build-live-iso.sh` — reproducible live ISO build entry point
- `scripts/` — first-boot and post-install setup
- `systemd/` — host-side service units
- `.github/workflows/` — CI build and test workflow
