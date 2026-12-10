# Delivery roadmap

## Milestone 1 — custom live installer boot

- [x] Add the GTK disk-selection frontend and read-only inventory.
- [x] Add a Debian Live build configuration for amd64.
- [x] Start the SMBKDV GTK interface automatically after live boot.
- [x] Build the live ISO in CI and validate GTK boot in Proxmox.
- [ ] Verify the installer media and all non-selected disks remain untouched.

## Milestone 2 — installer UX and planning

- [x] Add a disk review screen after Continue.
- [x] Define validated hostname, account, timezone, locale, keyboard, and boot-mode configuration.
- [x] Generate explicit UEFI/GPT or BIOS/GPT partition plans without executing disk commands.
- [x] Unit-test configuration validation and both boot-mode plans.
- [x] Add a GTK configuration step for hostname, account, password, timezone, locale, keyboard, and detected boot mode.
- [x] Validate settings and show the generated partition plan in the GUI without changing disks.
- [ ] Add a final destructive-operation review and explicit install confirmation.
- [ ] Add a visible progress log and structured error/recovery screen.

## Milestone 3 — privileged installation backend

- [x] Define and test a disk identity token (device path, major:minor, stable serial/WWN, model, and capacity).
- [x] Add a fail-closed preflight library that re-reads inventory and rejects root, mounted, swap, removable, read-only, or held devices.
- [x] Add backend safety tests using mocked block-device inventory; CI never runs destructive disk commands.
- [x] Implement a root-owned Unix-socket service with a strict, read-only preflight request schema and peer credential checks.
- [x] Connect the GTK configuration review to root-side disk identity revalidation; reject requests when the service is unavailable.
- [x] Define a non-executing staged-install contract requiring explicit destructive confirmation and fresh disk identity validation before every stage.\n- [ ] Connect the staged contract to a narrowly allowlisted root executor; no destructive stage runner is implemented yet.
- [ ] Implement GPT/EFI or BIOS boot partitioning and ext4 creation on the selected disk only.
- [ ] Install Debian 13 with debootstrap, kernel, initramfs, users, locale, network, and GRUB.
- [ ] Make installation stages idempotent where possible and record durable progress for recovery.
- [ ] Keep all additional disks and the live installer medium excluded from the target plan.

The current implementation validates settings, asks a root-owned local service to revalidate the selected disk, and describes an installation plan. A pure staged-execution contract now requires explicit destructive confirmation and revalidates the complete disk identity before every stage. It accepts only injected callbacks and typed stage names; it contains no command runner and performs no partitioning, formatting, mounting, or filesystem writes. The root service still exposes only read-only preflight. A narrowly allowlisted executor must be implemented and separately reviewed and tested in disposable VMs before it is enabled in the ISO.

## Milestone 4 — host provisioning

- [ ] Install Docker Engine from the official Debian Docker repository.
- [ ] Create persistent application and Samba directories.
- [ ] Install the host disk agent and mount-root systemd service.
- [ ] Apply systemd hardening and service ordering.
- [ ] Generate the admin token locally with restrictive permissions.
- [ ] Deploy a tested, pinned SMB Manager image.
- [ ] Verify health and authenticated disk inventory API.

## Milestone 5 — clean VM validation

- [ ] Install into a disposable Proxmox VM using BIOS.
- [ ] Install into a disposable Proxmox VM using UEFI.
- [ ] Confirm only the explicitly selected OS disk is modified.
- [ ] Confirm a second attached data disk is unchanged during install and first boot.
- [ ] Verify web UI, SMB operations, and disk inventory.
- [ ] Prepare a disposable data disk through the UI and verify host/container mount visibility.
- [ ] Reboot and verify managed mount restoration and socket persistence.
- [ ] Test interrupted installation and recovery behavior.

## Milestone 6 — release

- [ ] Add version tags and release notes.
- [ ] Publish ISO and SHA256 checksum.
- [ ] Document VM sizing, network setup, installation, upgrade, backup, and recovery.
- [ ] Mark the image stable only after all clean-install tests pass.
