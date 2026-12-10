# Architecture

## Scope

SMBKDV OS is a Debian 13 (Trixie) based appliance for x86_64 systems. It is not a custom Linux kernel or a Docker image: it is a normal Debian installation with an opinionated, reproducible provisioning layer and a custom installation ISO.

## Runtime layout

```text
Hardware / Proxmox VM
└── Debian 13 host
    ├── systemd
    │   ├── smb-disk-mount-root.service
    │   └── smb-disk-agent.service
    ├── Docker Engine
    │   └── smb-manager container (unprivileged)
    ├── Samba service/configuration
    ├── /mnt/samba
    └── /mnt/smb-manager
        └── <filesystem-uuid>/  managed data-disk mountpoints
```

## Host responsibilities

- Own the kernel, block devices, partition tables, filesystems, mounts, and /etc/fstab.
- Run the disk agent as a dedicated systemd service.
- Create and maintain the shared mount root before Docker starts.
- Run Docker Engine and persist application data/configuration.
- Provide Samba and the network services required by the appliance.

## Container responsibilities

- Provide the SMB Manager web application and API.
- Manage users, groups, shares, permissions, and storage registry.
- Communicate with the host disk agent only through its Unix socket API.
- Never receive privileged mode or unrestricted host device access.

## Disk lifecycle

### Initial installation

The Debian installer operates only on the system disk explicitly selected by the operator. Additional disks are not automatically partitioned, formatted, mounted, or added to the storage registry.

### Data-disk preparation

The web application requests an operation from the host agent. The agent independently re-reads device inventory and validates device identity and safety conditions before performing a destructive operation. The operation requires explicit confirmation. The filesystem is mounted below:

`/mnt/smb-manager/<filesystem-uuid>`

The application then records the managed filesystem in its persistent storage registry.

### Reformat

Reformat is a separate, destructive workflow. It must verify that the target is a registered managed disk, that no SMB shares reference it, and that no SMB clients or open files remain. The agent validates the disk identity, mount source, mount layout, and fstab entry again. It stages the replacement fstab before formatting and uses a preselected filesystem UUID so the mount configuration can be committed atomically after filesystem creation.

No installer or first-boot script may invoke prepare or reformat endpoints.

## Boot ordering

1. Local filesystems are mounted.
2. The managed mount-root service establishes /mnt/smb-manager as a shared mount root.
3. UUID-based managed disk mount units are restored.
4. The disk agent starts and exposes its Unix socket.
5. Docker starts the SMB Manager container.
6. Health checks verify the application and disk inventory API.

The exact systemd dependencies must be validated on a clean Debian 13 installation and after reboot.

## Installation approach

The target is a custom Debian Installer ISO using the official Debian 13 installer as its base, with version-controlled installer configuration and post-install provisioning. The operator must explicitly select the OS disk in the installer. Network-based package and container image installation is acceptable for the first milestone; offline installation can be considered later.

## Configuration and persistence

- Application state, Samba configuration, Samba database, and storage registry live on persistent host directories.
- Secrets are generated on the installed machine and are never embedded in the ISO or committed to Git.
- The deployed application image should be pinned to a tested version or immutable digest for each OS release.
- The installer must not copy production data or credentials from the reference VM.

## Compatibility

Initial target:

- Debian 13 (Trixie)
- amd64 / x86_64
- Proxmox VE virtual machines and compatible physical servers
- DHCP networking for the first milestone; static network configuration must be documented and tested before release
