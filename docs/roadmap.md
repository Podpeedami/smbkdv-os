# Delivery roadmap

## Milestone 1 — installer foundation

- [ ] Confirm Debian 13 point-release installer base and ISO build method.
- [ ] Add reproducible amd64 Debian Installer build configuration.
- [ ] Keep partitioning interactive so the operator chooses the OS disk.
- [ ] Add a post-install provisioning entry point.
- [ ] Build an ISO in CI and publish it as a test artifact (not a stable release).

## Milestone 2 — host provisioning

- [ ] Install Docker Engine from the official Debian Docker repository.
- [ ] Create persistent application and Samba directories.
- [ ] Install the host disk agent and mount-root systemd service.
- [ ] Apply systemd hardening and service ordering.
- [ ] Generate the admin token locally with restrictive permissions.
- [ ] Deploy a tested, pinned SMB Manager image.
- [ ] Verify health and authenticated disk inventory API.

## Milestone 3 — clean VM validation

- [ ] Install into a disposable Proxmox VM.
- [ ] Confirm only the explicitly selected OS disk is modified.
- [ ] Confirm a second attached data disk is unchanged during install and first boot.
- [ ] Verify web UI, SMB operations, and disk inventory.
- [ ] Prepare a disposable data disk through the UI and verify host/container mount visibility.
- [ ] Reboot and verify managed mount restoration and socket persistence.

## Milestone 4 — release

- [ ] Add version tags and release notes.
- [ ] Publish ISO and SHA256 checksum.
- [ ] Document VM sizing, network setup, installation, upgrade, backup, and recovery.
- [ ] Mark the image stable only after all clean-install tests pass.
