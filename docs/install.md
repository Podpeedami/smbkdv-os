# Installing SMBKDV OS

> **Experimental build:** this installer performs destructive operations on the explicitly selected system disk. Test only in a disposable VM. Never attach a disk containing valuable data as the selected system disk.

## Proxmox test VM

Recommended test configuration:

- 2 vCPU and 4 GiB RAM.
- 20 GiB or larger system disk (16 GiB minimum).
- A disk serial number configured in Proxmox so the installer can identify it stably.
- VirtIO SCSI or SATA controller.
- Network device attached to a bridge with DHCP access to Debian mirrors, GitHub, and npm package hosting.
- Test each firmware mode separately: SeaBIOS and OVMF/UEFI.
- For the data-preservation test, attach a second disposable disk. The installer must leave it untouched.

## Install

1. Download the ISO artifact from the successful [Build SMBKDV OS ISO workflow](https://github.com/Podpeedami/smbkdv-os/actions/workflows/build-iso.yml). Verify its SHA256 checksum.
2. Attach the ISO to the VM and boot it using the firmware mode being tested.
3. In the GTK installer, select the intended OS disk. Disks without stable serial/WWN identity, disks with mounted filesystems, swap, active holders, removable media, and the Live installer medium are blocked.
4. Review the disk identity and partition plan.
5. Enter the administrator password, hostname, timezone, locale, and keyboard layout.
6. On the final screen, type the exact device path shown (for example, `/dev/sda`) and choose **ERASE DISK AND INSTALL**. This erases only the selected system disk.
7. Wait for the complete installation to finish. The GTK window displays a percentage, current stage and detailed log. Debian, Docker, Samba, the host disk agent, native SMB Manager and the dashboard are installed before the installer reports success. Do not power off the VM during installation.
8. Detach the ISO and reboot into the installed system.

## First system boot

All application packages, source files, Python dependencies, frontend assets and systemd units are installed into the target root filesystem during the same GTK installation. No separate first-boot provisioning script is required. The services are enabled offline and start normally when Debian boots:

- `smb-manager.service` — native SMB Manager API and web application on localhost port 8082.
- `smbd.service` and `nmbd.service` — Samba.
- `smb-disk-agent.service` and `smb-disk-mount-root.service` — host disk management.
- `smbkdv-dashboard.service` — main dashboard on TCP port 80.
- `docker.service` — optional runtime for other applications.

The selected system disk is the only disk partitioned or formatted. Additional data disks are not modified.

Open the dashboard at `http://<server-ip>/` and sign in using the administrator password entered in the installer. A random API bearer token is generated separately and stored in `/opt/smbkdv/.env` with root-only permissions. The password hash is retained only to verify dashboard sign-in; the password itself is not stored.

## Required acceptance checks

- The VM boots from the installed disk in both SeaBIOS and OVMF/UEFI configurations.
- The administrator can log in locally and over SSH.
- All native application files, packages and systemd units were installed during the GTK installation; there is no first-boot provisioning stage.
- `smb-manager.service`, `smbd.service`, `smb-disk-agent.service`, `docker.service` and `smbkdv-dashboard.service` start on the first Debian boot.
- The native SMB Manager API is reachable on localhost port 8082.
- The SMBKDV OS dashboard opens on port 80, accepts the installation administrator password and lists network interfaces.
- The host disk-agent socket exists and its service is active.
- The second attached data disk retains its original partition table, filesystem signatures, UUIDs, and contents.
- Reboot restores the agent socket, Samba, SMB Manager, and dashboard services without manual commands.

Do not mark this image stable until all checks pass on a clean disposable VM.
