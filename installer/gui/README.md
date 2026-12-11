# SMBKDV OS graphical installer foundation

This directory contains the first GTK 3 frontend milestone for the custom SMBKDV
OS installer.

## Run on a Debian 13 graphical session

Install the runtime dependencies:

```sh
sudo apt-get update
sudo apt-get install -y python3 python3-gi gir1.2-gtk-3.0 util-linux
```

Run:

```sh
cd installer/gui
python3 main.py
```

For a text inventory suitable for diagnostics:

```sh
python3 disk_inventory.py
```

## Safety boundary in this milestone

- Inventory is read-only and uses `lsblk` plus `findmnt`.
- The disk backing the currently running root filesystem is blocked.
- Disks with mounted filesystems, swap descendants, removable media, or
  read-only status are blocked.
- The UI requires an explicit destructive-operation acknowledgement.
- **No partitioning, formatting, bootloader installation, or filesystem writes
  are implemented or invoked yet.**

The Debian Live image now starts a separate root-owned preflight service. The
GUI sends only the selected disk identity over a local Unix socket; the service
checks peer credentials, re-reads `lsblk` inventory, protects the running/live
medium, and rejects changed or unsafe devices. Its only supported operation is
read-only `preflight`.

This is not yet an installer executor. No partitioning, formatting, mounting,
Debian installation, or block-device writes are implemented. The destructive
backend must repeat identity validation immediately before each operation and
must never trust a device path passed by the UI alone.
