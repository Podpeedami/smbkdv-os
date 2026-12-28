#!/usr/bin/env python3
"""Debian 13 bootstrap for the SMBKDV installer.

Accepts a validated typed configuration and an already partitioned target disk.
The privileged install socket is the only caller.
"""
from __future__ import annotations

import os
import re
import ipaddress
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from disk_guard import DiskIdentity, DiskSafetyError
from disk_operations import partition_path
from native_provision import install_native_stack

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
    network_interface: str = "eth0"
    network_mode: str = "dhcp"
    network_address: str = ""
    network_gateway: str = ""
    network_dns: str = ""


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

    if config.network_mode not in ("dhcp", "static"):
        raise BootstrapError("network mode must be dhcp or static")

    if config.network_interface and (
        not isinstance(config.network_interface, str)
        or not re.fullmatch(r"[A-Za-z0-9_.-]{1,15}", config.network_interface)
        or config.network_interface in (".", "..")
    ):
        raise BootstrapError("invalid network interface name")

    if config.network_mode == "static":
        if not config.network_interface:
            raise BootstrapError("static network requires a selected Ethernet interface")
        try:
            address = ipaddress.IPv4Interface(config.network_address)
            gateway = ipaddress.IPv4Address(config.network_gateway)
            if gateway not in address.network:
                raise ValueError("gateway must be in the local subnet")
            dns_servers = [x.strip() for x in config.network_dns.split(",") if x.strip()]
            if not dns_servers:
                raise ValueError("at least one DNS server is required")
            for server in dns_servers:
                ipaddress.IPv4Address(server)
        except ValueError as exc:
            raise BootstrapError(f"invalid static network configuration: {exc}") from exc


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


def bootstrap_debian(
    expected: DiskIdentity,
    config: TargetConfig,
    *,
    revalidate: Callable[..., DiskIdentity],
    run: Callable[..., Any] = subprocess.run,
    mount_root: str = "/mnt/smbkdv-target",
    provisioning_dir: str = "/opt/smbkdv-installer/provisioning",
    progress: Callable[[int, str], None] | None = None,
) -> None:
    """Install Debian 13 and GRUB on the already partitioned selected disk."""
    validate_target_config(config)
    if not callable(revalidate):
        raise TypeError("root-side disk revalidation callback is required")
    if not expected.path.startswith("/dev/"):
        raise BootstrapError("invalid target disk")

    def report(percent: int, message: str) -> None:
        if progress:
            progress(percent, message)

    root = Path(mount_root)
    if root.exists() and any(root.iterdir()):
        raise BootstrapError("target mount directory is not empty")
    root.mkdir(parents=True, exist_ok=True)

    provisioning = Path(provisioning_dir)
    offline = provisioning / "offline"
    bootstrap_tar = offline / "smbkdv-bootstrap-trixie.tar"
    debian_repo = offline / "debian"
    if not bootstrap_tar.is_file() or not (debian_repo / "Packages.gz").is_file():
        raise BootstrapError("offline Debian bootstrap payload is incomplete")
    if not any(debian_repo.glob("*.deb")):
        raise BootstrapError("offline Debian package repository is empty")

    p1, p2 = partition_path(expected.path, 1), partition_path(expected.path, 2)
    mounts: list[str] = []
    allowed_mountpoints: set[str] = set()
    primary_error: Exception | None = None

    def verify() -> None:
        current = revalidate(allowed_mountpoints=allowed_mountpoints)
        if not isinstance(current, DiskIdentity) or current != expected:
            raise DiskSafetyError("selected disk identity changed during Debian installation")

    try:
        report(4, "Подключение разделов выбранного системного диска")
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

        target_offline = root / "opt/smbkdv-installer/provisioning/offline"
        target_repo = target_offline / "debian"
        target_offline.mkdir(parents=True, exist_ok=True)
        shutil.copytree(debian_repo, target_repo, dirs_exist_ok=True)
        _write(
            root,
            "/opt/smbkdv-installer/provisioning/offline/sources.list",
            "deb [trusted=yes arch=amd64] file:/opt/smbkdv-installer/provisioning/offline/debian ./\n",
        )

        report(10, "Установка базовой системы Debian 13")
        verify()
        include = [
            "linux-image-amd64", "systemd", "systemd-sysv", "sudo",
            "openssh-server", "ca-certificates", "curl", "gnupg", "locales",
            "keyboard-configuration", "tzdata", "grub-common", "nano",
        ]
        # Install the boot-mode-specific GRUB package only after debconf has
        # been preseeded for the exact non-interactive target layout.
        _run(run, [
            "debootstrap", "--verbose", "--arch=amd64", "--variant=minbase",
            "--unpack-tarball=" + str(bootstrap_tar),
            "--keyring=/usr/share/keyrings/debian-archive-keyring.gpg",
            "--components=main,contrib,non-free-firmware",
            "--include=" + ",".join(include), "trixie", str(root),
            "http://deb.debian.org/debian",
        ], env=dict(os.environ, DEBIAN_FRONTEND="noninteractive"))

        report(24, "Настройка пользователя, сети, локали и часового пояса")
        _write(root, "/etc/hostname", config.hostname + "\n")
        _write(root, "/etc/hosts", "127.0.0.1 localhost\n127.0.1.1 " + config.hostname + "\n")
        _write(root, "/etc/timezone", config.timezone + "\n")
        _write(root, "/etc/locale.gen", "\n".join(
            f"{loc} UTF-8" if loc == config.locale else f"# {loc} UTF-8"
            for loc in sorted(SUPPORTED_LOCALES)
        ) + "\n")
        _write(root, "/etc/default/locale", f"LANG={config.locale}\n")
        _write(root, "/etc/default/keyboard", f'XKBLAYOUT="{config.keyboard}"\nBACKSPACE="guess"\n')

        # Configure wired networking only when a physical NIC was detected.
        if config.network_interface:
            if config.network_mode == "dhcp":
                # Match Ethernet by link type, not by its temporary interface name.
                network_config = (
                    "[Match]\nName=en* eth*\n\n"
                    "[Network]\nDHCP=yes\n"
                )
            else:
                network_config = (
                    f"[Match]\nName={config.network_interface}\n\n[Network]\n"
                    f"Address={config.network_address}\n"
                    f"Gateway={config.network_gateway}\n"
                )
                for dns_server in config.network_dns.split(","):
                    dns_server = dns_server.strip()
                    if dns_server:
                        network_config += f"DNS={dns_server}\n"
            _write(root, "/etc/systemd/network/20-wired.network", network_config)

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

        report(32, "Установка системных пакетов и ядра")
        verify()
        noninteractive = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
        apt_options = [
            "-o", "Dir::Etc::sourcelist=/opt/smbkdv-installer/provisioning/offline/sources.list",
            "-o", "Dir::Etc::sourceparts=-",
        ]
        _run(run, ["chroot", str(root), "apt-get", *apt_options, "update"], env=noninteractive)
        _run(run, ["chroot", str(root), "apt-get", *apt_options, "install", "-y",
                   "linux-image-amd64", "systemd", "systemd-sysv",
                   "sudo", "openssh-server", "ca-certificates", "curl",
                   "gnupg", "locales", "keyboard-configuration",
                   "systemd-resolved", "firmware-amd-graphics",
                   "firmware-realtek", "wireless-regdb"], env=noninteractive)
        _run(run, ["chroot", str(root), "update-initramfs", "-u", "-k", "all"])
        _run(run, ["chroot", str(root), "ln", "-sfn",
                   "/run/systemd/resolve/stub-resolv.conf", "/etc/resolv.conf"])

        report(38, "Установка загрузчика GRUB")
        if config.boot_mode == "bios":
            # grub-pc is deliberately excluded from debootstrap and installed
            # only after its exact target disk has been preseeded.
            _run(run, ["chroot", str(root), "debconf-set-selections"],
                 input_text=f"grub-pc grub-pc/install_devices multiselect {expected.path}\n"
                            "grub-pc grub-pc/install_devices_empty boolean false\n")
            verify()
            _run(run, ["chroot", str(root), "apt-get", *apt_options, "install", "-y", "grub-pc"],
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
            _run(run, ["chroot", str(root), "apt-get", *apt_options, "install", "-y",
                       "grub-efi-amd64", "shim-signed"], env=noninteractive)
            verify()
            _run(run, ["chroot", str(root), "grub-install", "--target=x86_64-efi",
                       "--efi-directory=/boot/efi", "--bootloader-id=SMBKDV",
                       "--no-nvram", "--removable", "--recheck"], env=noninteractive)

        _run(run, ["chroot", str(root), "update-grub"])
        report(40, "Установка служб SMBKDV OS до первой перезагрузки")
        provisioning = Path(provisioning_dir)
        install_native_stack(
            root, provisioning, config.username, config.password_hash,
            run=run,
            progress=lambda percent, message: report(percent, message),
        )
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
