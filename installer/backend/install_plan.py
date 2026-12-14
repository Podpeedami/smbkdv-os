#!/usr/bin/env python3
"""Pure, non-destructive Debian installation planning.

This module validates operator configuration and produces an explicit
partition/provisioning plan. It never invokes commands or accesses block
devices; execution belongs to the separately privileged installer service.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal


class InstallPlanError(ValueError):
    """Invalid or unsafe installer configuration."""


@dataclass(frozen=True)
class InstallConfig:
    hostname: str
    username: str
    timezone: str
    user_password_hash: str
    locale: str = "en_US.UTF-8"
    keyboard: str = "us"
    boot_mode: Literal["uefi", "bios"] = "uefi"
    admin_token: str = ""


@dataclass(frozen=True)
class Partition:
    number: int
    name: str
    size_mib: int | None
    filesystem: str
    mountpoint: str | None
    type_code: str


@dataclass(frozen=True)
class InstallPlan:
    disk_path: str
    boot_mode: str
    partitions: tuple[Partition, ...]
    packages: tuple[str, ...]
    services: tuple[str, ...]


_HOSTNAME = re.compile(r"^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$")
_USERNAME = re.compile(r"^[a-z_][a-z0-9_-]{0,30}$")
_TIMEZONE = re.compile(r"^[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*$")
_CRYPT_HASH = re.compile(r"^\$(?:y|gy|2[aby]|5|6)\$[^\s:]{10,}$")
_WHOLE_DISK = re.compile(r"^/dev/(?:sd[a-z]+|vd[a-z]+|xvd[a-z]+|nvme\d+n\d+|mmcblk\d+)$")


def validate_password(password: str, confirmation: str) -> None:
    """Validate the local account password before hashing it."""
    if not isinstance(password, str) or len(password) < 4:
        raise InstallPlanError("Password must contain at least 4 characters.")
    if password != confirmation:
        raise InstallPlanError("The passwords do not match.")
    if "\\n" in password or "\\r" in password:
        raise InstallPlanError("Password must not contain line breaks.")


def validate_config(config: InstallConfig) -> None:
    if not _HOSTNAME.fullmatch(config.hostname):
        raise InstallPlanError("hostname must be a valid RFC-style host label")
    if not _USERNAME.fullmatch(config.username):
        raise InstallPlanError("username must be a valid lowercase Linux account name")
    if (
        not _TIMEZONE.fullmatch(config.timezone)
        or config.timezone.startswith("/")
        or ".." in config.timezone.split("/")
    ):
        raise InstallPlanError("timezone must be a relative IANA timezone name")
    if config.boot_mode not in ("uefi", "bios"):
        raise InstallPlanError("boot mode must be uefi or bios")
    if config.locale not in ("en_US.UTF-8", "de_DE.UTF-8", "ru_RU.UTF-8"):
        raise InstallPlanError("locale is not in the supported locale list")
    if config.keyboard not in ("us", "de", "ru"):
        raise InstallPlanError("keyboard layout is not supported")
    if not _CRYPT_HASH.fullmatch(config.user_password_hash):
        raise InstallPlanError("user password must be supplied as a supported crypt hash, never plaintext")
    if config.admin_token and len(config.admin_token) < 32:
        raise InstallPlanError("admin token must contain at least 32 characters")


def build_plan(disk_path: str, config: InstallConfig) -> InstallPlan:
    """Return a reviewable plan; caller must independently revalidate the disk."""
    validate_config(config)
    if not _WHOLE_DISK.fullmatch(disk_path):
        raise InstallPlanError("target must be a supported whole-disk device path")

    if config.boot_mode == "uefi":
        partitions = (
            Partition(1, "EFI System", 512, "vfat", "/boot/efi", "EF00"),
            Partition(2, "Debian root", None, "ext4", "/", "8300"),
        )
    else:
        partitions = (
            Partition(1, "BIOS boot", 2, "none", None, "EF02"),
            Partition(2, "Debian root", None, "ext4", "/", "8300"),
        )

    packages = (
        "linux-image-amd64",
        "systemd-sysv",
        "sudo",
        "openssh-server",
        "ca-certificates",
        "curl",
        "gnupg",
        "python3",
        "util-linux",
        "gdisk",
        "e2fsprogs",
        "locales",
        "keyboard-configuration",
    )
    services = (
        "ssh",
        "docker",
        "smb-disk-mount-root",
        "smb-disk-agent",
        "smb-manager",
    )
    return InstallPlan(
        disk_path=disk_path,
        boot_mode=config.boot_mode,
        partitions=partitions,
        packages=packages,
        services=services,
    )
