# Installing SMBKDV OS

> **Experimental build:** this installer performs destructive operations on the explicitly selected system disk. Test only in a disposable VM until the BIOS, UEFI, reboot, and second-disk preservation checks are complete.

## Proxmox test VM

Recommended test configuration:

- 2 vCPU and 4 GiB RAM.
- 20 GiB or larger system disk (16 GiB minimum).
- A disk serial number configured in Proxmox so the installer can identify it stably.
- VirtIO SCSI or SATA controller.
- Network device attached to a bridge with DHCP access to Debian and GitHub Container Registry.
- Test each firmware mode separately: SeaBIOS and OVMF/UEFI.
- For the data-preservation test, attach a second disposable disk. Never use a disk containing valuable data.

## Install

1. Download the ISO artifact from the successful [Build SMBKDV OS ISO workflow](https://github.com/Podpeedami/smbkdv-os/actions/workflows/build-iso.yml). Verify its SHA256 checksum.
2. Attach the ISO to the VM and boot it using the firmware mode being tested.
3. In the GTK installer, select the intended OS disk. Disks without stable serial/WWN identity, disks with mounted filesystems, swap, active holders, removable media, and the Live installer medium are blocked.
4. Review the disk identity and partition plan.
5. Enter the administrator password, hostname, timezone, locale, and keyboard layout.
6. On the final screen, type the exact device path shown (for example, `/dev/sda`) and choose **ERASE DISK AND INSTALL**.
7. Wait for the Debian installation and GRUB setup to complete. Do not power off the VM during installation.
8. Detach the ISO and reboot into the installed system.

## First boot

The first-boot service waits for network-online, then installs Docker Engine, the host disk agent, and SMB Manager. Provisioning is marked complete only after the container starts successfully. If provisioning fails, inspect:

```bash
sudo systemctl status smbdkv-firstboot.service
sudo journalctl -u smbdkv-firstboot.service -b --no-pager
```

The SMB Manager web interface is exposed on port **8082**. The generated admin token is stored in `/opt/smbkdv/.env`; keep it secret.

## Required acceptance checks

- The VM boots from the installed disk in both SeaBIOS and OVMF/UEFI configurations.
- The administrator can log in locally and over SSH.
- The first-boot service completes and does not rerun after its success marker is created.
- The SMB Manager container is healthy and reachable on port 8082.
- The host disk-agent socket exists and its service is active.
- The second attached data disk retains its original partition table, filesystem signatures, UUIDs, and contents.
- Reboot restores the agent socket and application services.

Do not mark this image stable until all checks pass on a clean disposable VM.
