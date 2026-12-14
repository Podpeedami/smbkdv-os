#!/usr/bin/env python3
"""Read-only block-device inventory for the SMBKDV graphical installer."""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import dataclass, asdict
from typing import Any


@dataclass(frozen=True)
class Disk:
    path: str
    name: str
    size_bytes: int
    model: str
    serial: str
    transport: str
    removable: bool
    read_only: bool
    system: bool
    mounted: bool
    has_swap: bool
    eligible: bool
    reason: str
    wwn: str = ""
    major_minor: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _run(*args: str) -> str:
    return subprocess.check_output(
        args, text=True, encoding="utf-8", errors="replace",
        stderr=subprocess.DEVNULL,
    ).strip()


def _root_disks() -> set[str]:
    """Return physical whole-disk paths backing the current root filesystem."""
    try:
        source = _run("findmnt", "--noheadings", "--output", "SOURCE", "/")
        rows = json.loads(_run("lsblk", "--json", "--inverse", "--paths",
                               "--output", "PATH,TYPE", source)).get("blockdevices", [])
    except (OSError, subprocess.CalledProcessError, json.JSONDecodeError):
        # Debian Live on Ventoy may expose its medium as /dev/mapper/ventoy.
        # lsblk --inverse can exit with status 32 for device-mapper nodes.
        # Reuse the privileged guard's sysfs graph resolver so the USB backing
        # disk is never offered as an installation target.
        try:
            # The ISO build installs privileged backend modules separately
            # under /usr/local/lib/smbkdv-installer, not beside this GUI file.
            backend_lib = "/usr/local/lib/smbkdv-installer"
            if backend_lib not in sys.path:
                sys.path.insert(0, backend_lib)
            from disk_guard import _sysfs_backing_disks
            medium = _run("findmnt", "--noheadings", "--output", "SOURCE", "/")
            if medium and medium != "overlay":
                return _sysfs_backing_disks(medium)
            for mountpoint in ("/run/live/medium", "/lib/live/mount/medium"):
                try:
                    medium = _run("findmnt", "--noheadings", "--output", "SOURCE", mountpoint)
                except (OSError, subprocess.CalledProcessError):
                    continue
                if medium:
                    return _sysfs_backing_disks(medium)
        except (OSError, subprocess.CalledProcessError, RuntimeError):
            pass
        return set()

    result: set[str] = set()

    def visit(node: dict[str, Any]) -> None:
        if node.get("type") == "disk" and node.get("path"):
            result.add(node["path"])
        for child in node.get("children") or []:
            visit(child)

    for row in rows:
        visit(row)
    return result


def inventory() -> list[Disk]:
    """List whole disks and explain why a disk is not a safe install target."""
    raw = json.loads(_run(
        "lsblk", "--json", "--bytes", "--paths",
        "--output", "NAME,PATH,TYPE,SIZE,MODEL,SERIAL,WWN,TRAN,RM,RO,MAJ:MIN,FSTYPE,MOUNTPOINTS"
    ))
    system_disks = _root_disks()
    disks: list[Disk] = []

    def walk(node: dict[str, Any]) -> None:
        children = node.get("children") or []
        if node.get("type") == "disk":
            descendants = [node]

            def collect(item: dict[str, Any]) -> None:
                for child in item.get("children") or []:
                    descendants.append(child)
                    collect(child)

            collect(node)
            mounted = any(
                any(point for point in (item.get("mountpoints") or []))
                or bool(item.get("mountpoint"))
                for item in descendants
            )
            has_swap = any(
                str(item.get("fstype") or "").lower() == "swap"
                for item in descendants
            )
            path = str(node.get("path") or node.get("name") or "")
            system = path in system_disks
            removable = bool(node.get("rm"))
            read_only = bool(node.get("ro"))
            reasons = []
            if not path:
                reasons.append("device path unavailable")
            if system:
                reasons.append("contains the running system")
            if mounted:
                reasons.append("has mounted filesystems")
            if has_swap:
                reasons.append("contains active or configured swap")
            if removable:
                reasons.append("removable media is not supported")
            if read_only:
                reasons.append("device is read-only")
            if not str(node.get("serial") or "").strip() and not str(node.get("wwn") or "").strip():
                reasons.append("stable serial/WWN is not reported")
            if not str(node.get("maj:min") or "").strip():
                reasons.append("major:minor identity is unavailable")
            if int(node.get("size") or 0) < 16 * 1024**3:
                reasons.append("system disk must be at least 16 GiB")
            eligible = not reasons
            disks.append(Disk(
                path=path,
                name=str(node.get("name") or ""),
                size_bytes=int(node.get("size") or 0),
                model=str(node.get("model") or "").strip(),
                serial=str(node.get("serial") or "").strip(),
                transport=str(node.get("tran") or "").strip(),
                removable=removable,
                read_only=read_only,
                system=system,
                mounted=mounted,
                has_swap=has_swap,
                eligible=eligible,
                reason="; ".join(reasons) if reasons else "available",
                wwn=str(node.get("wwn") or "").strip(),
                major_minor=str(node.get("maj:min") or "").strip(),
            ))
        for child in children:
            walk(child)

    for item in raw.get("blockdevices", []):
        walk(item)
    return disks


if __name__ == "__main__":
    print(json.dumps([disk.to_dict() for disk in inventory()], indent=2))
