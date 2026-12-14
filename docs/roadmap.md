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
- [x] Add a visible percentage progress bar, current stage and streamed install log.

## Milestone 3 — privileged installation backend

- [x] Define and test a disk identity token (device path, major:minor, stable serial/WWN, model, and capacity).
- [x] Add a fail-closed preflight library that re-reads inventory and rejects root, mounted, swap, removable, read-only, or held devices.
- [x] Add backend safety tests using mocked block-device inventory; CI never runs destructive disk commands.
- [x] Implement a root-owned Unix-socket service with a strict, read-only preflight request schema and peer credential checks.
- [x] Connect the GTK configuration review to root-side disk identity revalidation; reject requests when the service is unavailable.
- [x] Define a non-executing staged-install contract requiring explicit destructive confirmation and fresh disk identity validation before every stage.
- [x] Connect the typed install request to a separate root-owned service with peer credential checks and streamed stage events.
- [x] Add an isolated, allowlisted GPT/EFI or BIOS partitioning and filesystem-creation module with exact-path confirmation and fresh identity checks; not yet connected to the ISO service.
- [x] Add an isolated Debian 13 debootstrap/configuration/GRUB executor with target-only mounts and cleanup; not yet connected to the ISO service.
- [ ] Make installation stages idempotent where possible and record durable progress for recovery.
- [ ] Keep all additional disks and the live installer medium excluded from the target plan.

The current ISO still validates settings, asks a root-owned local service to revalidate the selected disk, and describes an installation plan. Isolated backend modules now implement target-only partitioning/formatting and Debian 13 bootstrap/GRUB operations with typed inputs, exact-path destructive confirmation, and fresh identity checks. The typed install executor is exposed through a separate root-owned service and called by the GTK GUI only after exact-path confirmation. The executor streams percentage progress through partitioning, Debian bootstrap, package installation, native SMB Manager frontend/Python setup, service installation and completion. The complete native SMBKDV stack is provisioned into the mounted target filesystem before the installer reports success; no first-boot provisioning service is required. This is an experimental destructive build; disposable BIOS/UEFI VM tests, second-disk preservation checks, interrupted-install recovery, and a full post-reboot SMBKDV health test remain release blockers.

## Milestone 4 — host provisioning

- [x] Install Docker Engine from Debian packages as an optional runtime.
- [x] Create persistent application and Samba directories.
- [x] Install the pinned host disk agent and mount-root systemd services.
- [x] Install native SMB Manager, build its frontend, and install its Python dependencies during the Debian installation.
- [x] Install and enable Samba and native SMB Manager systemd services before first boot.
- [x] Generate a random API token and store the administrator password hash in a root-only environment file.
- [x] Serve the SMBKDV dashboard on port 80 and authenticate it using the administrator password entered during installation.
- [x] Add start/stop/restart controls for SMB Manager and related services to the dashboard Services page.
- [ ] Verify all services and health endpoints after a clean install and reboot.

## Milestone 5 — clean VM validation

- [ ] Install into a disposable Proxmox VM using BIOS.
- [ ] Install into a disposable Proxmox VM using UEFI.
- [ ] Confirm only the explicitly selected OS disk is modified.
- [ ] Confirm a second attached data disk is unchanged during install and first boot.
- [ ] Verify web UI on port 80, password login, SMB operations, and disk inventory.
- [ ] Prepare a disposable data disk through the UI and verify native host mount visibility.
- [ ] Reboot and verify managed mount restoration and socket persistence.
- [ ] Test interrupted installation and recovery behavior.

## Milestone 6 — release

- [ ] Add version tags and release notes.
- [ ] Publish ISO and SHA256 checksum.
- [ ] Document VM sizing, network setup, installation, upgrade, backup, and recovery.
- [ ] Mark the image stable only after all clean-install tests pass.
