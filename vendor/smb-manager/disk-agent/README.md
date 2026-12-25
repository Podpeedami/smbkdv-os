# SMB Manager host disk agent

The host-side agent runs outside Docker and exposes a narrow API over a root-owned Unix domain socket. The SMB Manager container receives only this socket and a dedicated shared mount root; it never receives `/dev`, host root, or privileged mode.

## Operations

- `GET /v1/disks`: fixed, read-only `lsblk` inventory plus detected software RAID arrays.
- `POST /v1/raid/create`: create a named RAID 0 or RAID 1 from 2-8 explicitly confirmed whole physical disks, format the new array as ext4, register its UUID in `/etc/fstab` and `/etc/mdadm/mdadm.conf`, and mount it below `/mnt/smb-manager/<UUID>`. The agent revalidates every disk identity, system-disk ancestry, mounts, swap, holders, and unique serial numbers immediately before wiping signatures and creating the array.
- `POST /v1/disks/prepare`: explicitly confirmed preparation of one whole disk as GPT + one ext4 partition, followed by UUID-based mounting and an `/etc/fstab` entry.
- `POST /v1/disks/mount-existing`: mount an existing, unmounted ext4 partition by its verified UUID. It never writes a partition table or filesystem and never invokes mkfs. The filesystem is mounted at `/mnt/smb-manager/<UUID>` and registered in `/etc/fstab`.\n- `POST /v1/disks/unmount`: unmount a managed filesystem, remove its exact managed fstab entry, and preserve the filesystem and all files. The SMB Manager API first refuses while any SMB share references the disk or any SMB session, tree connection, or open file remains active.\n- `POST /v1/disks/reformat`: explicitly confirmed reformatting of the single ext4 partition on an already-managed disk. The partition table is preserved; the filesystem UUID, mountpoint, fstab entry, and systemd mount unit are refreshed.
- Other methods and paths are rejected.

The mount-existing request includes the exact partition path and expected ext4 UUID from the current inventory. It refuses the system disk, mounted devices, active swap, device holders, non-ext4 filesystems, and UUID changes. The unmount request includes the managed disk path and UUID; it verifies the source device, exact fstab entry, and absence of nested mounts before stopping the generated mount unit. Neither operation formats or deletes data. Removing an SMB share from the share list removes only the Samba share configuration; it does not delete the directory or its contents.\n\nThe prepare request must include the exact device path, the current serial, major:minor device number, and byte size from inventory, and `confirm: "FORMAT /dev/DEVICE"`. The reformat request additionally identifies the exact partition and its current filesystem UUID, and requires `confirm: "REFORMAT /dev/DEVICE"`. The agent re-reads inventory immediately before acting and refuses system disks, unexpected mountpoints, nested mounts, read-only or removable disks, devices with holders, changed device identities, missing serial numbers, non-managed filesystems, or disks with anything other than one partition. Duplicate mount records from shared mount propagation are normalized before these checks. Before stopping the current mount or running `mkfs.ext4`, reformatting generates the next UUID and creates, writes, and fsyncs the complete replacement `fstab` file. The filesystem is formatted with that predetermined UUID, verified, and only then is the staged file atomically renamed over `/etc/fstab`. A staging or permission error therefore occurs before the destructive step. The SMB Manager API separately refuses reformatting while an SMB share references the managed storage or any SMB session, tree connection, or open file remains active. Formatting is destructive.

Commands are fixed absolute executable paths with fixed arguments. No shell is used and no arbitrary command, filesystem type, mountpoint, or fstab option is accepted from the client. Mountpoints are created only below `/mnt/smb-manager/<filesystem-uuid>`.

## Security model

- Unix socket only: `/run/smb-disk-agent/agent.sock`.
- Socket directory is root-owned `0750`; socket is root-owned `0660`. `RuntimeDirectoryPreserve=yes` keeps the directory inode stable across agent restarts so Docker's bind mount does not become stale when the socket is recreated.
- Agent runs as root and has a bounded CAP_SYS_ADMIN capability for partition-table ioctls. Direct mount syscalls are denied with SystemCallFilter; filesystems are mounted by a generated systemd mount unit in the host namespace. Filesystem, kernel, namespace, and capability restrictions remain enabled.
- The service receives write access to `/dev`, `/etc`, and `/mnt/smb-manager`. The agent only changes `/etc/fstab` and stages its atomic replacement file in the same directory; `/etc` is writable in the service namespace because POSIX atomic rename requires write access to the parent directory. The agent still exposes no general shell.
- A separate, fixed-purpose `smb-disk-mount-root.service` creates the shared mount root in the host namespace. The agent asks PID 1 to start the UUID-based mount unit generated from fstab; this avoids mount-namespace propagation problems. Managed entries use `noauto` so they cannot race the shared mount-root setup during early boot. Once the root is ready, the agent restores those UUID mounts before Docker starts.
- Do not add privileged mode, host devices, or `/dev` mounts to the SMB Manager container. The disk agent is not given mount syscalls or host mount-namespace access. The SMB Manager container receives no capabilities.

## Install on Debian 13

Install the required host tools:

```bash
apt-get update
apt-get install -y util-linux gdisk parted e2fsprogs
```

Copy this directory to the VM, then install:

```bash
install -d -m 0755 /opt/smb-disk-agent
install -m 0755 agent.py /opt/smb-disk-agent/agent.py
install -m 0644 smb-disk-agent.service /etc/systemd/system/smb-disk-agent.service
install -m 0644 smb-disk-mount-root.service /etc/systemd/system/smb-disk-mount-root.service
systemctl daemon-reload
systemctl enable --now smb-disk-mount-root.service smb-disk-agent.service
systemctl status --no-pager smb-disk-agent
```

## Verify inventory

```bash
curl --fail --silent --show-error \
  --unix-socket /run/smb-disk-agent/agent.sock \
  http://localhost/v1/disks | python3 -m json.tool
```

Never send a prepare or reformat request until the UI has displayed the exact disk identity and the operator has explicitly confirmed data destruction. Before reformatting, remove every SMB share that uses the target disk and disconnect all SMB clients; the application checks both conditions again server-side using the managed share registry and `smbstatus --json`.


## Software RAID

The OTA-updated host agent checks for `mdadm` at startup. If it is absent, it invokes a fixed, isolated `systemd-run` job to refresh Debian package metadata and install only `mdadm`; it does not accept package names or commands from the Dashboard. RAID creation is limited to RAID 0 and RAID 1, with 2-8 whole disks and an exact confirmation phrase (`CREATE RAID0 <name>` or `CREATE RAID1 <name>`). Creating an array irreversibly erases the selected disks. RAID 0 has no redundancy; RAID 1 mirrors data. Neither replaces backups. The agent records the array in mdadm configuration and mounts the ext4 filesystem by UUID. Array deletion and reshape are intentionally not exposed by this API.
