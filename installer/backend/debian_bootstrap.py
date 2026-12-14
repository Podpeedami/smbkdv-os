#!/usr/bin/env python3
"""Debian 13 bootstrap for the SMBKDV installer.

Accepts a validated typed configuration and an already partitioned target disk.
The privileged install socket is the only caller.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from disk_guard import DiskIdentity, DiskSafetyError
from disk_operations import partition_path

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
    zoneinfo = Path("/usr/share/zoneinfo").joinpath(*config.timezone.split("/"))
    if not zoneinfo.is_file():
        raise BootstrapError("timezone does not exist in the installer zoneinfo database")
    if not CRYPT_HASH.fullmatch(config.password_hash):
        raise BootstrapError("password must be a crypt hash")
    if config.locale not in SUPPORTED_LOCALES or config.keyboard not in SUPPORTED_KEYBOARDS:
        raise BootstrapError("unsupported locale or keyboard layout")
    if config.boot_mode not in ("uefi", "bios"):
        raise BootstrapError("boot mode must be uefi or bios")


def _run(
    run: Callable[..., Any],
    argv: list[str],
    *,
    input_text: str | None = None,
    env: dict[str, str] | None = None,
) -> Any:
    try:
        return run(
            argv, input=input_text, env=env, text=True, encoding="utf-8",
            errors="replace", check=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        stderr = getattr(exc, "stderr", None)
        stdout = getattr(exc, "stdout", None)
        details = []
        if stderr:
            details.append(f"stderr: {stderr.strip()}")
        if stdout:
            details.append(f"stdout: {stdout.strip()}")
        if not details:
            details.append(str(exc))
        returncode = getattr(exc, "returncode", None)
        code = f" (exit {returncode})" if returncode is not None else ""
        raise BootstrapError(f"{argv[0]} failed{code}: " + " | ".join(details)) from exc


def _write(root: Path, relative: str, content: str, mode: int = 0o644) -> None:
    path = root / relative.lstrip("/")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        path.unlink()
    path.write_text(content, encoding="utf-8")
    os.chmod(path, mode)


def _copy_file(root: Path, source: Path, relative: str, mode: int = 0o644) -> None:
    """Copy a file without decoding it; dashboard assets may be binary."""
    path = root / relative.lstrip("/")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        path.unlink()
    shutil.copyfile(source, path)
    os.chmod(path, mode)


def _host_resolver_config() -> str:
    try:
        lines = Path("/etc/resolv.conf").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        raise BootstrapError(f"cannot read installer DNS configuration: {exc}") from exc
    nameservers = [line.strip() for line in lines if line.strip().startswith(("nameserver ", "search ", "options "))]
    if not any(line.startswith("nameserver ") for line in nameservers):
        raise BootstrapError("installer has no usable DNS nameserver")
    return "\n".join(nameservers) + "\n"


def bootstrap_debian(
    expected: DiskIdentity,
    config: TargetConfig,
    *,
    revalidate: Callable[..., DiskIdentity],
    run: Callable[..., Any] = subprocess.run,
    mount_root: str = "/mnt/smbkdv-target",
    provisioning_dir: str = "/opt/smbkdv-installer/provisioning",
) -> None:
    """Install Debian 13 and GRUB on the already partitioned selected disk."""
    validate_target_config(config)
    if not callable(revalidate):
        raise TypeError("root-side disk revalidation callback is required")
    if not expected.path.startswith("/dev/"):
        raise BootstrapError("invalid target disk")

    root = Path(mount_root)
    if root.exists() and any(root.iterdir()):
        raise BootstrapError("target mount directory is not empty")
    root.mkdir(parents=True, exist_ok=True)

    p1, p2 = partition_path(expected.path, 1), partition_path(expected.path, 2)
    mounts: list[str] = []
    allowed_mountpoints: set[str] = set()
    primary_error: Exception | None = None

    def verify() -> None:
        current = revalidate(allowed_mountpoints=allowed_mountpoints)
        if not isinstance(current, DiskIdentity) or current != expected:
            raise DiskSafetyError("selected disk identity changed during Debian installation")

    try:
        verify()
        _run(run, ["mount", p2, str(root)])
        mounts.append(str(root))
        allowed_mountpoints.add(str(root))

        if config.boot_mode == "uefi":
            efi = root / "boot/efi"
            efi.mkdir(parents=True, exist_ok=True)
            verify()
            _run(run, ["mount", p1, str(efi)])
            mounts.append(str(efi))
            allowed_mountpoints.add(str(efi))

        verify()
        include = [
            "linux-image-amd64", "systemd", "systemd-sysv", "sudo",
            "openssh-server", "ca-certificates", "curl", "gnupg", "locales",
            "keyboard-configuration", "tzdata", "grub-common",
        ]
        # Install the boot-mode-specific GRUB package only after debconf has
        # been preseeded for the exact non-interactive target layout.
        _run(run, [
            "debootstrap", "--verbose", "--arch=amd64", "--variant=minbase",
            "--keyring=/usr/share/keyrings/debian-archive-keyring.gpg",
            "--components=main,contrib,non-free-firmware",
            "--include=" + ",".join(include), "trixie", str(root),
            "https://deb.debian.org/debian",
        ], env=dict(os.environ, DEBIAN_FRONTEND="noninteractive"))

        _write(root, "/etc/hostname", config.hostname + "\n")
        _write(root, "/etc/hosts", "127.0.0.1 localhost\n127.0.1.1 " + config.hostname + "\n")
        _write(root, "/etc/timezone", config.timezone + "\n")
        _write(root, "/etc/locale.gen", "\n".join(
            f"{loc} UTF-8" if loc == config.locale else f"# {loc} UTF-8"
            for loc in sorted(SUPPORTED_LOCALES)
        ) + "\n")
        _write(root, "/etc/default/locale", f"LANG={config.locale}\n")
        _write(root, "/etc/default/keyboard", f'XKBLAYOUT="{config.keyboard}"\nBACKSPACE="guess"\n')

        # Give apt in the chroot working DNS without binding host /etc over it.
        _write(root, "/etc/resolv.conf", _host_resolver_config())

        # Enable DHCP on wired interfaces on first boot.
        _write(root, "/etc/systemd/network/20-wired.network",
               "[Match]\nName=en*\n\n[Network]\nDHCP=yes\n")
        _write(root, "/etc/systemd/network/21-wired.network",
               "[Match]\nName=eth*\n\n[Network]\nDHCP=yes\n")

        verify()
        _run(run, ["chroot", str(root), "useradd", "--create-home", "--shell",
                   "/bin/bash", "--groups", "sudo", config.username])
        _run(run, ["chroot", str(root), "chpasswd", "--encrypted"],
             input_text=f"{config.username}:{config.password_hash}\n")
        _run(run, ["chroot", str(root), "locale-gen", config.locale])
        _run(run, ["chroot", str(root), "ln", "-sf",
                   f"/usr/share/zoneinfo/{config.timezone}", "/etc/localtime"])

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

        for source, target in (("/dev", "dev"), ("/dev/pts", "dev/pts"),
                               ("/proc", "proc"), ("/sys", "sys")):
            dest = root / target
            dest.mkdir(parents=True, exist_ok=True)
            verify()
            _run(run, ["mount", "--bind", source, str(dest)])
            mounts.append(str(dest))

        verify()
        noninteractive = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
        _run(run, ["chroot", str(root), "apt-get", "update"], env=noninteractive)
        _run(run, ["chroot", str(root), "apt-get", "install", "-y",
                   "linux-image-amd64", "systemd", "systemd-sysv",
                   "sudo", "openssh-server", "ca-certificates", "curl",
                   "gnupg", "locales", "keyboard-configuration"], env=noninteractive)

        if config.boot_mode == "bios":
            # grub-pc is deliberately excluded from debootstrap and installed
            # only after its exact target disk has been preseeded.
            _run(run, ["chroot", str(root), "debconf-set-selections"],
                 input_text=f"grub-pc grub-pc/install_devices multiselect {expected.path}\n"
                            "grub-pc grub-pc/install_devices_empty boolean false\n")
            verify()
            _run(run, ["chroot", str(root), "apt-get", "install", "-y", "grub-pc"],
                 env=noninteractive)
            verify()
            _run(run, ["chroot", str(root), "grub-install", "--target=i386-pc",
                       "--recheck", expected.path], env=noninteractive)
        else:
            # Avoid the interactive EFI-device question during package setup;
            # the explicit removable-media install is performed afterwards.
            _run(run, ["chroot", str(root), "debconf-set-selections"],
                 input_text="grub-efi-amd64 grub-efi/install_devices multiselect\n"
                            "grub-efi-amd64 grub-efi/install_devices_empty boolean true\n")
            verify()
            _run(run, ["chroot", str(root), "apt-get", "install", "-y",
                       "grub-efi-amd64", "shim-signed"], env=noninteractive)
            verify()
            _run(run, ["chroot", str(root), "grub-install", "--target=x86_64-efi",
                       "--efi-directory=/boot/efi", "--bootloader-id=SMBKDV",
                       "--no-nvram", "--removable", "--recheck"], env=noninteractive)

        _run(run, ["chroot", str(root), "update-grub"])
        _run(run, ["chroot", str(root), "systemctl", "enable", "ssh"])
        _run(run, ["chroot", str(root), "systemctl", "enable", "systemd-networkd"])
        _run(run, ["chroot", str(root), "systemctl", "enable", "systemd-networkd-wait-online.service"])

        # Install the appliance host-provisioning script into the target.
        # It runs once on first boot, after networking is available.
        provisioning = Path(provisioning_dir)
        setup_script = provisioning / "install-smbkdv.sh"
        firstboot_unit = provisioning / "smbkdv-firstboot.service"
        if not setup_script.is_file() or not firstboot_unit.is_file():
            raise BootstrapError("SMBKDV first-boot provisioning files are missing from the installer")
        _write(root, "/opt/smbkdv-os/install-smbkdv.sh",
               setup_script.read_text(encoding="utf-8"), 0o750)
        _write(root, "/etc/systemd/system/smbkdv-firstboot.service",
               firstboot_unit.read_text(encoding="utf-8"), 0o644)

        dashboard_dir = provisioning / "web"
        dashboard_unit = provisioning / "smbkdv-dashboard.service"
        if not (dashboard_dir / "server.py").is_file() or not (dashboard_dir / "index.html").is_file():
            raise BootstrapError("SMBKDV dashboard files are missing from the installer")
        if not dashboard_unit.is_file():
            raise BootstrapError("SMBKDV dashboard systemd unit is missing from the installer")
        for source in dashboard_dir.rglob("*"):
            if not source.is_file():
                continue
            # Python bytecode is generated during tests/builds and must not be
            # shipped with the dashboard. Other assets are copied as raw bytes.
            if "__pycache__" in source.parts or source.suffix in {".pyc", ".pyo"}:
                continue
            relative = source.relative_to(dashboard_dir)
            _copy_file(root, source, f"/opt/smbkdv-os/web/{relative}", 0o644)
        _write(root, "/opt/smbkdv-os/smbkdv-dashboard.service",
               dashboard_unit.read_text(encoding="utf-8"), 0o644)
        verify()
        _run(run, ["chroot", str(root), "systemctl", "enable", "smbkdv-firstboot.service"])
        verify()
    except Exception as exc:
        primary_error = exc

    cleanup_errors: list[str] = []
    for target in reversed(mounts):
        try:
            _run(run, ["umount", target])
        except Exception as exc:
            cleanup_errors.append(f"{target}: {exc}")

    if primary_error is not None:
        if cleanup_errors:
            message = f"{primary_error}; additionally failed to unmount: " + "; ".join(cleanup_errors)
            if isinstance(primary_error, DiskSafetyError):
                raise DiskSafetyError(message) from primary_error
            raise BootstrapError(message) from primary_error
        if isinstance(primary_error, (BootstrapError, DiskSafetyError)):
            raise primary_error
        raise BootstrapError(f"Debian installation failed: {primary_error}") from primary_error
    if cleanup_errors:
        raise BootstrapError("installation completed but cleanup failed to unmount: " + "; ".join(cleanup_errors))
