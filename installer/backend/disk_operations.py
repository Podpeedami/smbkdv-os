#!/usr/bin/env python3
"""Allowlisted first destructive stage for the SMBKDV Debian installer.

This module is deliberately not exposed by the read-only preflight socket yet.
It is wired into the privileged install service only after its tests and VM
validation. All commands are argv arrays; no shell or client-supplied command
is accepted.
"""
from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from typing import Any

from disk_guard import DiskIdentity, DiskSafetyError


class InstallOperationError(RuntimeError):
    """Raised when a destructive disk operation cannot be completed safely."""


WHOLE_DISK = re.compile(r"^/dev/(?:sd[a-z]+|vd[a-z]+|xvd[a-z]+|nvme\d+n\d+|mmcblk\d+)$")


def partition_path(disk: str, number: int) -> str:
    if not WHOLE_DISK.fullmatch(disk) or number not in (1, 2):
        raise InstallOperationError("unsupported disk or partition number")
    suffix = "p" if re.search(r"(?:nvme\d+n\d+|mmcblk\d+)$", disk) else ""
    return f"{disk}{suffix}{number}"


def _partition_table(boot_mode: str) -> str:
    if boot_mode == "uefi":
        return (
            "label: gpt\n"
            "unit: sectors\n\n"
            "start=2048, size=1048576, type=U, name=\"EFI System\"\n"
            "start=1050624, type=linux, name=\"SMBKDV root\"\n"
        )
    if boot_mode == "bios":
        return (
            "label: gpt\n"
            "unit: sectors\n\n"
            "start=2048, size=4096, type=21686148-6449-6E6F-744E-656564454649, name=\"BIOS boot\"\n"
            "start=6144, type=linux, name=\"SMBKDV root\"\n"
        )
    raise InstallOperationError("boot mode must be uefi or bios")


def _run_checked(run: Callable[..., Any], argv: list[str], *, input_text: str | None = None) -> Any:
    try:
        return run(
            argv,
            input=input_text,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = getattr(exc, "stderr", None) or str(exc)
        raise InstallOperationError(f"command failed ({argv[0]}): {detail}") from exc


def partition_and_format(
    expected: DiskIdentity,
    *,
    boot_mode: str,
    confirmed: bool,
    confirmation_text: str,
    revalidate: Callable[[], DiskIdentity],
    run: Callable[..., Any] = subprocess.run,
    exists: Callable[[str], bool] | None = None,
) -> tuple[str, ...]:
    """Partition and format only the selected disk after explicit confirmation.

    confirmation_text must exactly equal the selected device path. The
    caller must obtain this value through a second, explicit GUI confirmation.
    A fresh root-side identity check runs immediately before each destructive
    command. This function is not yet connected to the live ISO service.
    """
    if confirmed is not True or confirmation_text != expected.path:
        raise InstallOperationError(
            "explicit confirmation must repeat the exact target device path"
        )
    if not WHOLE_DISK.fullmatch(expected.path):
        raise InstallOperationError("target must be a supported whole disk")
    if expected.size_bytes < 16 * 1024**3:
        raise InstallOperationError("system disk must be at least 16 GiB")
    if boot_mode not in ("uefi", "bios"):
        raise InstallOperationError("unsupported boot mode")
    if not callable(revalidate):
        raise TypeError("a root-side disk revalidation callback is required")

    def verify() -> None:
        current = revalidate()
        if not isinstance(current, DiskIdentity) or current != expected:
            raise DiskSafetyError("selected disk identity changed during installation")

    table = _partition_table(boot_mode)
    verify()
    _run_checked(
        run,
        ["sfdisk", "--wipe", "always", "--wipe-partitions", "always", expected.path],
        input_text=table,
    )

    verify()
    _run_checked(run, ["partprobe", expected.path])
    _run_checked(run, ["udevadm", "settle", "--timeout=15"])

    p1 = partition_path(expected.path, 1)
    p2 = partition_path(expected.path, 2)
    if exists is None:
        import os
        exists = os.path.exists
    if not exists(p1) or not exists(p2):
        raise InstallOperationError("expected target partitions did not appear")

    formatted: list[str] = []
    if boot_mode == "uefi":
        verify()
        _run_checked(run, ["mkfs.vfat", "-F", "32", "-n", "SMBKDV_EFI", p1])
        formatted.append(p1)

    verify()
    _run_checked(run, ["mkfs.ext4", "-F", "-L", "SMBKDV_ROOT", p2])
    formatted.append(p2)

    result = _run_checked(
        run,
        ["lsblk", "--json", "--tree", "--paths", "--output", "PATH,TYPE", expected.path],
    )
    try:
        tree = json.loads(result.stdout).get("blockdevices") or []
    except (AttributeError, TypeError, ValueError) as exc:
        raise InstallOperationError("cannot verify the resulting partition layout") from exc
    if len(tree) != 1:
        raise InstallOperationError("unexpected block-device inventory after partitioning")
    children = tree[0].get("children") or []
    actual = {item.get("path") for item in children}
    if actual != {p1, p2}:
        raise InstallOperationError("partition layout differs from the reviewed plan")

    return tuple(formatted)
