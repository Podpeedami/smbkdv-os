# Delivery roadmap

## Milestone 1 — custom live installer boot

- [x] Add the GTK disk-selection frontend and read-only inventory.
- [x] Add a Debian Live build configuration for amd64.
- [x] Start the SMBKDV GTK interface automatically after live boot.
- [x] Build the live ISO in CI and validate GTK boot in Proxmox.
- [ ] Verify the installer media and all non-selected disks remain untouched.

## Milestone 2 — installation backend

- [x] Define and test a disk identity token (device path, major:minor, stable serial/WWN, model, and capacity).
- [x] Add a fail-closed preflight library that re-reads inventory and rejects root, mounted, swap, removable, read-only, or held devices.
- [x] Add backend safety tests using mocked block-device inventory; CI never runs destructive disk commands.
- [ ] Run preflight from a privileged, narrowly scoped installer service immediately before use.
- [ ] Connect GUI confirmation to the backend and require an explicit destructive acknowledgement.
- [ ] Implement GPT/EFI and root filesystem creation only on the confirmed system disk.
- [ ] Install Debian 13 with debootstrap, kernel, initramfs, and GRUB for the boot mode.

The current backend milestone is preflight-only. It does not partition, format, mount, or write to any block device.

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
