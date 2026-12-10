#!/usr/bin/env python3
"""Debian 13 bootstrap and target configuration for the SMBKDV installer.

This executor is intentionally not exposed through the live ISO preflight
socket yet. It accepts a typed, validated configuration and an already
partitioned target disk. All subprocesses use fixed argv; no shell is used.
"""
from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from disk_guard import DiskIdentity, DiskSafetyError
from disk_operations import partition_path, InstallOperationError

HOSTNAME = re.compile(r"^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$")
USERNAME = re.compile(r"^[a-z_][a-z0-9_-]{0,30}$")
CRYPT_HASH = re.compile(r"^\$(?:y|gy|2[aby]|5|6)\$[^\s:]{10,}$")
TIMEZONE = re.compile(r"^[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*$")
SUPPORTED_LOCALES = {"en_US.UTF-8", "de_DE.UTF-8", "ru_RU.UTF-8"}
SUPPORTED_KEYBOARDS = {"us", "de", "ru"}


class BootstrapError(RuntimeError):
    """Raised when Debian bootstrap or target configuration fails."""


@dataclass(frozen=True)
class TargetConfig:
    hostname: str
    username: str
    timezone: str
    password_hash: str
    locale: str
    keyboard: str
    boot_mode: str


def validate_target_config(config: TargetConfig) -> None:
    if not HOSTNAME.fullmatch(config.hostname):
        raise BootstrapError("invalid hostname")
    if not USERNAME.fullmatch(config.username):
        raise BootstrapError("invalid administrator username")
    if not TIMEZONE.fullmatch(config.timezone) or ".." in config.timezone.split("/"):
        raise BootstrapError("invalid timezone")
    if not CRYPT_HASH.fullmatch(config.password_hash):
        raise BootstrapError("password must be a crypt hash")
    if config.locale not in SUPPORTED_LOCALES or config.keyboard not in SUPPORTED_KEYBOARDS:
        raise BootstrapError("unsupported locale or keyboard layout")
    if config.boot_mode not in ("uefi", "bios"):
        raise BootstrapError("boot mode must be uefi or bios")


def _run(run: Callable[..., Any], argv: list[str], *, input_text: str | None = None) -> Any:
    try:
        return run(
            argv, input=input_text, text=True, check=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = getattr(exc, "stderr", None) or str(exc)
        raise BootstrapError(f"{argv[0]} failed: {detail}") from exc


def _write(root: Path, relative: str, content: str, mode: int = 0o644) -> None:
    path = root / relative.lstrip("/")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    os.chmod(path, mode)


def bootstrap_debian(
    expected: DiskIdentity,
    config: TargetConfig,
    *,
    revalidate: Callable[[], DiskIdentity],
    run: Callable[..., Any] = subprocess.run,
    mount_root: str = "/mnt/smbkdv-target",
    efi_mode: bool | None = None,
) -> None:
    """Install Debian 13, configure base OS and install GRUB on selected disk.

    Caller must have separately partitioned/formatted the selected disk.
    Only its partition nodes are mounted. The function always attempts to
    unmount in reverse order after failure.
    """
    validate_target_config(config)
    if not callable(revalidate):
        raise TypeError("root-side disk revalidation callback is required")
    if not expected.path.startswith("/dev/"):
        raise BootstrapError("invalid target disk")

    root = Path(mount_root)
    if root.exists() and any(root.iterdir()):
        raise BootstrapError("target mount directory is not empty")
    root.mkdir(parents=True, exist_ok=True)

    def verify() -> None:
        current = revalidate()
        if not isinstance(current, DiskIdentity) or current != expected:
            raise DiskSafetyError("selected disk identity changed during Debian installation")

    p1 = partition_path(expected.path, 1)
    p2 = partition_path(expected.path, 2)
    mounts: list[str] = []

    try:
        verify()
        _run(run, ["mount", p2, str(root)])
        mounts.append(str(root))

        if config.boot_mode == "uefi":
            efi = root / "boot/efi"
            efi.mkdir(parents=True, exist_ok=True)
            verify()
            _run(run, ["mount", p1, str(efi)])
            mounts.append(str(efi))

        verify()
        include = [
            "linux-image-amd64", "systemd-sysv", "sudo", "openssh-server",
            "ca-certificates", "curl", "gnupg", "locales",
            "keyboard-configuration", "grub-common",
        ]
        if config.boot_mode == "uefi":
            include.extend(["grub-efi-amd64", "shim-signed", "efibootmgr"])
        else:
            include.append("grub-pc")
        _run(run, [
            "debootstrap", "--arch=amd64", "--variant=minbase",
            "--include=" + ",".join(include), "trixie", str(root),
            "http://deb.debian.org/debian",
        ])

        # Base identity/configuration. Values are validated and written as
        # files rather than interpolated into shell commands.
        _write(root, "/etc/hostname", config.hostname + "\n")
        _write(root, "/etc/hosts",
               "127.0.0.1 localhost\n127.0.1.1 " + config.hostname + "\n")
        _write(root, "/etc/timezone", config.timezone + "\n")
        _write(root, "/etc/locale.gen",
               "\n".join(
                   f"{loc} UTF-8" if loc == config.locale else f"# {loc} UTF-8"
                   for loc in sorted(SUPPORTED_LOCALES)
               ) + "\n")
        _write(root, "/etc/default/locale", f'LANG={config.locale}\n')
        _write(root, "/etc/default/keyboard",
               f'XKBLAYOUT="{config.keyboard}"\nBACKSPACE="guess"\n')

        # Use fixed chroot argv and feed account data through stdin to avoid
        # exposing a password hash in command-line arguments.
        verify()
        _run(run, ["chroot", str(root), "useradd", "--create-home", "--shell", "/bin/bash", "--groups", "sudo", config.username])
        _run(run, ["chroot", str(root), "chpasswd", "--encrypted"], input_text=f"{config.username}:{config.password_hash}\n")
        _run(run, ["chroot", str(root), "locale-gen", config.locale])
        _run(run, ["chroot", str(root), "ln", "-sf", f"/usr/share/zoneinfo/{config.timezone}", "/etc/localtime"])

        # fstab uses UUIDs obtained from the two known target partitions.
        verify()
        root_uuid = _run(run, ["blkid", "-s", "UUID", "-o", "value", p2]).stdout.strip()
        if not root_uuid:
            raise BootstrapError("could not determine root filesystem UUID")
        entries = [f"UUID={root_uuid} / ext4 defaults,noatime 0 1"]
        if config.boot_mode == "uefi":
            efi_uuid = _run(run, ["blkid", "-s", "UUID", "-o", "value", p1]).stdout.strip()
            if not efi_uuid:
                raise BootstrapError("could not determine EFI filesystem UUID")
            entries.append(f"UUID={efi_uuid} /boot/efi vfat umask=0077 0 1")
        _write(root, "/etc/fstab", "\n".join(entries) + "\n")

        # Bind only the standard virtual filesystems needed by chroot.
        for source, target in (("/dev", "dev"), ("/dev/pts", "dev/pts"), ("/proc", "proc"), ("/sys", "sys")):
            dest = root / target
            dest.mkdir(parents=True, exist_ok=True)
            verify()
            _run(run, ["mount", "--bind", source, str(dest)])
            mounts.append(str(dest))

        verify()
        _run(run, ["chroot", str(root), "apt-get", "update"])
        _run(run, ["chroot", str(root), "apt-get", "install", "-y",
                   "linux-image-amd64", "systemd-sysv", "sudo",
                   "openssh-server", "ca-certificates", "curl", "gnupg",
                   "locales", "keyboard-configuration"])
        verify()
        if config.boot_mode == "uefi":
            _run(run, ["chroot", str(root), "grub-install", "--target=x86_64-efi",
                       "--efi-directory=/boot/efi", "--bootloader-id=SMBKDV",
                       "--recheck"])
        else:
            _run(run, ["chroot", str(root), "grub-install", "--target=i386-pc",
                       "--recheck", expected.path])
        _run(run, ["chroot", str(root), "update-grub"])
        _run(run, ["chroot", str(root), "systemctl", "enable", "ssh"])
        verify()
    except (BootstrapError, DiskSafetyError):
        raise
    except Exception as exc:
        raise BootstrapError(f"Debian installation failed: {exc}") from exc
    finally:
        for target in reversed(mounts):
            try:
                run(["umount", target], text=True, check=True,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            except Exception:
                # Preserve the original failure; caller must report a cleanup
                # warning and keep the installer environment available.
                pass
