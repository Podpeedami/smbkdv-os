#!/usr/bin/env python3
"""Fail-closed preflight checks for the future destructive installer backend.

This module deliberately performs no partitioning, formatting, mounting, or
filesystem writes. It captures a disk identity and revalidates it immediately
before a later installation stage is allowed to proceed.
"""
from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from typing import Any, Callable


class DiskSafetyError(RuntimeError):
    """Raised when a target cannot be proven safe for installation."""


@dataclass(frozen=True)
class DiskIdentity:
    path: str
    size_bytes: int
    model: str
    serial: str
    wwn: str
    major_minor: str

    @classmethod
    def from_node(cls, node: dict[str, Any]) -> "DiskIdentity":
        return cls(
            path=str(node.get("path") or ""),
            size_bytes=int(node.get("size") or 0),
            model=str(node.get("model") or "").strip(),
            serial=str(node.get("serial") or "").strip(),
            wwn=str(node.get("wwn") or "").strip(),
            major_minor=str(node.get("maj:min") or "").strip(),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "size_bytes": self.size_bytes,
            "model": self.model,
            "serial": self.serial,
            "wwn": self.wwn,
            "major_minor": self.major_minor,
        }


def _walk(node: dict[str, Any]):
    yield node
    for child in node.get("children") or []:
        yield from _walk(child)


def _sysfs_backing_disks(source: str, sysfs_root: str = "/sys/class/block") -> set[str]:
    """Resolve physical whole disks below partitions and device-mapper nodes.

    Ventoy exposes its ISO filesystem through /dev/mapper/ventoy. Some lsblk
    versions return status 32 for an inverse query on that mapper node. The
    kernel sysfs slave graph is the authoritative fallback and does not depend
    on lsblk's inverse-tree handling.
    """
    import os
    import stat
    from pathlib import Path

    root = Path(sysfs_root)
    # findmnt may report mapper aliases, including /dev/mapper/ventoy.
    # Resolve both the alias and the kernel device name; sysfs uses dm-N.
    source_path = source.split("[", 1)[0].strip()
    resolved_source = os.path.realpath(source_path)
    names = [Path(resolved_source).name, Path(source_path).name]

    # The /dev/mapper/<name> node may be missing entirely in a Live session.
    # Device Mapper still exposes its logical name through sysfs dm/name.
    # Match that name to the kernel dm-N node before walking its slaves.
    source_name = Path(source_path).name
    try:
        for candidate in root.iterdir():
            try:
                mapper_name = (candidate / "dm" / "name").read_text().strip()
            except OSError:
                continue
            if mapper_name == source_name:
                names.append(candidate.name)
    except OSError as exc:
        raise DiskSafetyError(
            f"cannot inspect sysfs block devices for {source}: {exc}"
        ) from exc

    # /dev/mapper/<name> is not guaranteed to be a symlink. On some Live/Ventoy
    # boots it is a block-device node whose realpath remains /dev/mapper/ventoy.
    # Match its kernel major:minor against sysfs' block-device "dev" attributes.
    try:
        device_stat = os.stat(source_path)
        if stat.S_ISBLK(device_stat.st_mode):
            wanted = f"{os.major(device_stat.st_rdev)}:{os.minor(device_stat.st_rdev)}"
            for candidate in root.iterdir():
                try:
                    if (candidate / "dev").read_text().strip() == wanted:
                        names.append(candidate.name)
                except (OSError, FileNotFoundError):
                    continue
    except OSError:
        pass

    pending = list(dict.fromkeys(name for name in names if name))
    visited: set[str] = set()
    disks: set[str] = set()

    while pending:
        current = pending.pop()
        if current in visited:
            continue
        visited.add(current)
        entry = root / current
        if not entry.exists():
            continue

        slaves = entry / "slaves"
        try:
            children = sorted(item.name for item in slaves.iterdir())
        except FileNotFoundError:
            children = []
        except OSError as exc:
            raise DiskSafetyError(f"cannot inspect backing devices for {source}: {exc}") from exc

        if children:
            pending.extend(children)
            continue

        try:
            resolved_entry = entry.resolve(strict=True)
        except OSError as exc:
            raise DiskSafetyError(f"cannot resolve sysfs device for {source}: {exc}") from exc

        # A partition's sysfs directory is nested below its parent disk.
        if (entry / "partition").exists():
            parent = resolved_entry.parent.name
            parent_entry = root / parent
            if parent_entry.exists():
                disks.add(f"/dev/{parent}")
            continue

        # A leaf block device without a partition marker is a whole device.
        disks.add(f"/dev/{current}")

    return disks


def _root_disk_paths(run: Callable[..., str], sysfs_root: str = "/sys/class/block") -> set[str]:
    """Return disks backing the live root and installer medium.

    Debian Live commonly exposes an overlay root. In that case the read-only
    installer medium is the authoritative physical device that must be kept
    out of the target set. Device-mapper media (including Ventoy) are resolved
    through sysfs when lsblk's inverse query cannot handle the mapper node.
    """
    sources: list[str] = []
    try:
        root_source = run("findmnt", "--noheadings", "--output", "SOURCE", "/").strip()
        if root_source and root_source != "overlay":
            sources.append(root_source)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise DiskSafetyError(f"cannot identify the running root filesystem: {exc}") from exc

    for mountpoint in ("/run/live/medium", "/lib/live/mount/medium"):
        try:
            medium_source = run(
                "findmnt", "--noheadings", "--output", "SOURCE", mountpoint
            ).strip()
        except (OSError, subprocess.CalledProcessError):
            continue
        if medium_source:
            sources.append(medium_source)
            break

    if not sources:
        raise DiskSafetyError("cannot identify the live installer medium or running root disk")

    result: set[str] = set()
    for source in sources:
        try:
            raw = json.loads(run(
                "lsblk", "--json", "--inverse", "--paths", "--output", "PATH,TYPE", source
            ))
        except (OSError, subprocess.CalledProcessError, ValueError, json.JSONDecodeError) as exc:
            try:
                fallback = _sysfs_backing_disks(source, sysfs_root=sysfs_root)
            except DiskSafetyError as fallback_error:
                raise DiskSafetyError(
                    f"cannot resolve backing disk for {source}: lsblk failed ({exc}); "
                    f"sysfs fallback failed ({fallback_error})"
                ) from exc
            if fallback:
                result.update(fallback)
                continue
            raise DiskSafetyError(
                f"cannot resolve backing disk for {source}: lsblk failed ({exc}); "
                "sysfs fallback found no physical backing device"
            ) from exc

        def visit(node: dict[str, Any]) -> None:
            if node.get("type") in ("disk", "rom", "loop") and node.get("path"):
                # ROM/loop devices cannot pass the whole-disk target allowlist,
                # but recording them makes optical-media live boots safe too.
                result.add(str(node["path"]))
            for child in node.get("children") or []:
                visit(child)

        for node in raw.get("blockdevices") or []:
            visit(node)

    if not result:
        raise DiskSafetyError("root/live installer backing disk could not be proven")
    return result

def _load_inventory(run: Callable[..., str]) -> list[dict[str, Any]]:
    try:
        raw = run(
            "lsblk", "--json", "--bytes", "--paths",
            "--output",
            "NAME,PATH,TYPE,SIZE,MODEL,SERIAL,WWN,TRAN,RM,RO,MAJ:MIN,FSTYPE,MOUNTPOINTS",
        )
        return json.loads(raw).get("blockdevices") or []
    except (OSError, subprocess.CalledProcessError, ValueError, json.JSONDecodeError) as exc:
        raise DiskSafetyError(f"cannot read block-device inventory: {exc}") from exc


def _holders(path: str) -> list[str]:
    name = path.rsplit("/", 1)[-1]
    try:
        import os
        return sorted(os.listdir(f"/sys/class/block/{name}/holders"))
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise DiskSafetyError(f"cannot inspect holders for {path}: {exc}") from exc


def validate_target(
    expected: DiskIdentity,
    *,
    run: Callable[..., str] | None = None,
    root_disks: set[str] | None = None,
    holders: Callable[[str], list[str]] = _holders,
    allowed_mountpoints: set[str] | None = None,
) -> DiskIdentity:
    """Re-read live inventory and fail closed unless identity and safety match."""
    if run is None:
        def run(*args: str) -> str:
            return subprocess.check_output(
                args, text=True, encoding="utf-8", errors="replace",
                stderr=subprocess.PIPE,
            )

    if not expected.path.startswith("/dev/") or expected.path in ("/dev", "/dev/null"):
        raise DiskSafetyError("invalid target device path")

    current_roots = root_disks if root_disks is not None else _root_disk_paths(run)
    if expected.path in current_roots:
        raise DiskSafetyError("target contains the currently running system")

    nodes = _load_inventory(run)
    matches = [
        node for node in nodes
        if node.get("type") == "disk" and node.get("path") == expected.path
    ]
    if len(matches) != 1:
        raise DiskSafetyError("selected whole disk is missing or ambiguous")

    node = matches[0]
    current = DiskIdentity.from_node(node)
    if current.size_bytes <= 0 or current.size_bytes != expected.size_bytes:
        raise DiskSafetyError("disk capacity changed since selection")
    if not current.major_minor or current.major_minor != expected.major_minor:
        raise DiskSafetyError("disk device identity (major:minor) changed")
    if current.model != expected.model:
        raise DiskSafetyError("disk model changed since selection")
    if current.serial != expected.serial or current.wwn != expected.wwn:
        raise DiskSafetyError("disk serial/WWN changed since selection")
    if not (current.serial or current.wwn):
        raise DiskSafetyError("disk has no stable serial or WWN; refusing destructive installation")
    if bool(node.get("rm")):
        raise DiskSafetyError("removable disks are not supported as system targets")
    if bool(node.get("ro")):
        raise DiskSafetyError("target disk is read-only")

    descendants = list(_walk(node))
    allowed = allowed_mountpoints or set()
    mounted_points = {
        str(point)
        for item in descendants
        for point in (item.get("mountpoints") or [item.get("mountpoint")])
        if point
    }
    if mounted_points - allowed:
        raise DiskSafetyError("target disk or one of its partitions is mounted")
    if any(str(item.get("fstype") or "").lower() == "swap" for item in descendants):
        raise DiskSafetyError("target disk contains active or configured swap")
    for item in descendants:
        device_path = str(item.get("path") or "")
        if device_path and holders(device_path):
            raise DiskSafetyError("target disk or one of its partitions has active device holders")

    return current
