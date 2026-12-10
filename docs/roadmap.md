# Delivery roadmap

## Milestone 1 — custom live installer boot

- [x] Add the GTK disk-selection frontend and read-only inventory.
- [x] Add a Debian Live build configuration for amd64.
- [x] Start the SMBKDV GTK interface automatically after live boot.
- [ ] Build the live ISO in CI and validate BIOS/UEFI boot in Proxmox.
- [ ] Verify the installer media and all non-selected disks remain untouched.

## Milestone 2 — installation backend

- [ ] Define and test a disk identity token (device path plus stable hardware identity and capacity).
- [ ] Revalidate the selected disk in a privileged backend immediately before use.
- [ ] Add explicit destructive confirmation in the GUI.
- [ ] Implement GPT/EFI and root filesystem creation only on the confirmed system disk.
- [ ] Install Debian 13 with debootstrap, kernel, initramfs, and GRUB for the boot mode.
- [ ] Add backend tests with mocked block-device commands; never run destructive tests on CI disks.

## Milestone 3 — host provisioning

- [ ] Install Docker Engine from the official Debian Docker repository.
- [ ] Create persistent application and Samba directories.
- [ ] Install the host disk agent and mount-root systemd service.
- [ ] Apply systemd hardening and service ordering.
- [ ] Generate the admin token locally with restrictive permissions.
- [ ] Deploy a tested, pinned SMB Manager image.
- [ ] Verify health and authenticated disk inventory API.

## Milestone 4 — clean VM validation

- [ ] Install into a disposable Proxmox VM.
- [ ] Confirm only the explicitly selected OS disk is modified.
- [ ] Confirm a second attached data disk is unchanged during install and first boot.
- [ ] Verify web UI, SMB operations, and disk inventory.
- [ ] Prepare a disposable data disk through the UI and verify host/container mount visibility.
- [ ] Reboot and verify managed mount restoration and socket persistence.

## Milestone 5 — release

- [ ] Add version tags and release notes.
- [ ] Publish ISO and SHA256 checksum.
- [ ] Document VM sizing, network setup, installation, upgrade, backup, and recovery.
- [ ] Mark the image stable only after all clean-install tests pass.
