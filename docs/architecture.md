# Architecture

## Scope

SMBKDV OS is a Debian 13 (Trixie) based appliance for x86_64 systems. It is a normal Debian installation with an opinionated provisioning layer and a custom Debian Live ISO that starts a GTK installer. The live environment is the installer; the installed target is a separate Debian system.

## Runtime layout

```text
Hardware / Proxmox VM
└── Debian 13 host
    ├── systemd
    │   ├── smb-disk-mount-root.service
    │   ├── smb-disk-agent.service
    │   ├── smb-manager-prepare.service
    │   ├── smbd.service
    │   └── smb-manager.service (native FastAPI application)
    ├── Docker Engine (optional platform runtime)
    ├── /mnt/samba
    └── /mnt/smb-manager
        └── <filesystem-uuid>/  managed data-disk mountpoints
```

## Installer architecture

The ISO boots Debian Live and starts the GTK installer automatically. The installer inventories disks read-only. The operator selects one system disk, reviews its identity, configures the host, and confirms that this disk may be erased.

The installer is divided into three trust boundaries:

1. GTK frontend: gathers settings, displays the disk identity and plan, and reports progress. It does not run shell commands as root.
2. Unprivileged planner: validates settings and produces a typed, reviewable UEFI or BIOS installation plan. It does not modify block devices.
3. Narrow privileged executor: a separate root-owned local service accepts only a strict typed install request, checks Unix peer credentials, re-reads live block-device inventory, validates the selected disk identity before each stage, and executes an allowlisted sequence. It does not accept arbitrary commands.

The selected disk identity includes its canonical device path, capacity, model, serial/WWN, and major:minor number. Any mismatch, missing stable identity, mounted descendant, active swap, removable/read-only flag, active holder, or overlap with the running live system must stop installation. The live medium and all non-selected disks are always excluded.

UEFI installs use GPT, an EFI System Partition, and an ext4 root partition. BIOS installs use GPT with a BIOS boot partition and an ext4 root partition. The executor must detect the actual boot mode and reject a plan that does not match it. No swap partition is created by default.

The installation pipeline uses debootstrap to create Debian 13, install the kernel and initramfs, configure locale/timezone/keyboard/network/user accounts, install GRUB for the active boot mode, then provision the complete native application stack into the mounted target root before the installer reports success. The same progress stream reports percentage and individual stages. Docker, Samba, the host disk agent, native SMB Manager, Python dependencies, built frontend assets and the SMBKDV dashboard are installed and their systemd units enabled offline. No first-boot provisioning unit is used. The dashboard listens on port 80; SMB Manager remains a native service bound only to localhost port 8082. The installation administrator password is verified by the dashboard against its stored crypt hash, while a separate random API token is generated for service-to-service authentication. Secrets are generated on the target and are never embedded in the ISO or logged.

## Host responsibilities

- Own the kernel, block devices, partition tables, filesystems, mounts, and /etc/fstab.
- Run the disk agent as a dedicated systemd service.
- Create and maintain the managed mount root before the disk agent and SMB services start.
- Run the SMB Manager API as a native systemd service and Samba as the host `smbd.service`.
- Serve the main SMBKDV OS dashboard on TCP port 80 and expose authenticated SMB Manager operations through the dashboard API proxy.
- Keep Docker Engine available as an optional runtime for other applications; SMB Manager does not depend on it.
- Persist application state, Samba databases/configuration, and share data on host filesystems.

## Native SMB Manager responsibilities

- Serve the SMB Manager web application and API through `smb-manager.service`.
- Manage Linux users/groups, Samba users, shares, permissions, and storage registry.
- Communicate with the host disk agent through its Unix socket API.
- Run with the minimum host privileges currently required by account, ACL, and Samba management operations; the API is protected by the administrator token and must remain LAN-restricted.

## Disk lifecycle

### Initial installation

The installer operates only on the system disk explicitly selected by the operator. Additional disks are not automatically partitioned, formatted, mounted, or added to the storage registry.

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
5. `smb-manager-prepare.service` restores managed accounts and validates Samba configuration.
6. `smbd.service` starts Samba, then `smb-manager.service` starts the web application and API.
7. Health checks verify the application, Samba, and disk inventory API.

The dashboard service starts on TCP port 80; SMB Manager is bound only to localhost port 8082 and is managed from the dashboard's Services page. The exact systemd dependencies must be validated on a clean Debian 13 installation and after reboot.

## Configuration and persistence

- Application state, Samba configuration, Samba database, and storage registry live on persistent host directories.
- Secrets are generated on the installed machine and are never embedded in the ISO or committed to Git.
- The native SMB Manager source revision and Python dependencies should be pinned and tested for each OS release.
- The installer must not copy production data or credentials from the reference VM.

## Compatibility

Initial target:

- Debian 13 (Trixie)
- amd64 / x86_64
- Proxmox VE virtual machines and compatible physical servers
- DHCP networking for the first milestone; static network configuration must be documented and tested before release
