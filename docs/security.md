# Security requirements

These requirements are release blockers, not optional hardening suggestions.

## Installer safety

- The operator must explicitly select the OS installation disk.
- Show the selected disk model, capacity, and stable identifiers before writing its partition table.
- Clearly warn that the selected OS disk will be erased.
- Never automatically choose a disk by assuming it is /dev/sda.
- Never partition, format, or mount additional data disks during installation.
- Do not copy disks, files, credentials, or application state from the reference VM.

## Disk agent

- Run on the Debian host as a dedicated systemd service.
- Keep the Unix socket restricted to the application service account/group and root.
- Revalidate device path, serial, major:minor, size, filesystem UUID, mount source, and current mount state immediately before destructive operations.
- Use fixed executable paths and argument arrays; never invoke a shell with user-supplied input.
- Accept only fixed mount roots and explicitly supported filesystems/options.
- Reject the system disk, root backing device, active swap, devices with holders, read-only/removable devices, unexpected partitions, and unexpected/nested mounts.
- Stage fstab updates in the same directory and atomically replace the file only after the new filesystem identity has been verified.
- Keep systemd sandboxing enabled. Do not solve permission issues by running an unrestricted privileged container.

## Container boundary

- SMB Manager must not use Docker privileged mode.
- Do not pass /dev wholesale into the application container.
- Mount the agent socket directory with the minimum access required.
- The application must send structured requests; the agent must independently validate every request.

## Secrets

- Generate the admin token on the installed host using a cryptographically secure random source.
- Never place tokens, passwords, private keys, or production .env files in the ISO.
- Do not print secret values in installer output or CI logs.
- Set restrictive permissions on environment and state files.

## Release requirements

- Publish SHA256 checksums for every ISO.
- Record source commit, Debian installer base version, and tested SMB Manager image digest.
- Test installation in a disposable VM with at least one separate, blank data disk attached.
- Verify that the data disk remains unchanged through install and first boot.
- Test reboot, agent socket availability, mount restoration, application health, and disk inventory.
