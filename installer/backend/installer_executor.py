#!/usr/bin/env python3
"""Separate privileged installer endpoint.

This endpoint is intentionally separate from the read-only preflight service.
It accepts one typed install request, never arbitrary commands, and streams
stage events as newline-delimited JSON.
"""
from __future__ import annotations

import json
import socket
import subprocess
import traceback
from pathlib import Path
from typing import Any, Callable

from disk_guard import DiskIdentity, DiskSafetyError, validate_target
from disk_operations import partition_and_format
from debian_bootstrap import BootstrapError, TargetConfig, bootstrap_debian, validate_target_config
from installer_service import _authorized_peer

SOCKET_PATH = "/run/smbkdv-installer/install.sock"
MAX_REQUEST = 16 * 1024
TOP_LEVEL_FIELDS = {"protocol", "action", "identity", "confirmation", "config"}
IDENTITY_FIELDS = {"path", "size_bytes", "model", "serial", "wwn", "major_minor"}
CONFIG_FIELDS = {"hostname", "username", "timezone", "password_hash", "locale", "keyboard", "boot_mode", "network_interface", "network_mode", "network_address", "network_gateway", "network_dns"}


class InstallRequestError(ValueError):
    """Raised when an install request is malformed or incomplete."""


def _identity(data: Any) -> DiskIdentity:
    if not isinstance(data, dict) or set(data) != IDENTITY_FIELDS:
        raise InstallRequestError("disk identity has missing or unexpected fields")
    if not isinstance(data["path"], str):
        raise InstallRequestError("invalid target path")
    if type(data["size_bytes"]) is not int or data["size_bytes"] <= 0:
        raise InstallRequestError("disk capacity must be a positive integer")
    for key in ("model", "serial", "wwn", "major_minor"):
        if not isinstance(data[key], str) or len(data[key]) > 256:
            raise InstallRequestError(f"invalid disk identity field: {key}")
    if not data["major_minor"] or not (data["serial"] or data["wwn"]):
        raise InstallRequestError("stable disk identity is required")
    return DiskIdentity(**data)


def _config(data: Any) -> TargetConfig:
    if not isinstance(data, dict) or set(data) != CONFIG_FIELDS:
        raise InstallRequestError("installation configuration has missing or unexpected fields")
    if any(not isinstance(value, str) for value in data.values()):
        raise InstallRequestError("all installation configuration values must be strings")
    config = TargetConfig(**data)
    validate_target_config(config)
    return config


def execute_install_request(
    payload: Any,
    *,
    inventory_run: Callable[..., str] | None = None,
    command_run: Callable[..., Any] = subprocess.run,
    progress: Callable[[str, int, str], None] | None = None,
    partitioner: Callable[..., Any] = partition_and_format,
    bootstrapper: Callable[..., Any] = bootstrap_debian,
    boot_mode_detector: Callable[[], str] | None = None,
) -> dict[str, Any]:
    """Validate and execute a single explicit installation request."""
    if not isinstance(payload, dict) or set(payload) != TOP_LEVEL_FIELDS:
        raise InstallRequestError("request must contain exactly protocol, action, identity, confirmation, and config")
    if type(payload["protocol"]) is not int or payload["protocol"] != 1 or payload["action"] != "install":
        raise InstallRequestError("unsupported installer protocol or action")

    expected = _identity(payload["identity"])
    config = _config(payload["config"])
    if payload["confirmation"] != expected.path:
        raise InstallRequestError("confirmation must exactly match the selected target device path")
    if config.boot_mode not in ("uefi", "bios"):
        raise InstallRequestError("unsupported boot mode")
    if boot_mode_detector is None:
        boot_mode_detector = lambda: "uefi" if Path("/sys/firmware/efi").is_dir() else "bios"
    if config.boot_mode != boot_mode_detector():
        raise InstallRequestError("selected boot mode does not match the firmware mode of the running installer")

    if inventory_run is None:
        def inventory_run(*args: str) -> str:
            return subprocess.check_output(
                args, text=True, encoding="utf-8", errors="replace",
                stderr=subprocess.PIPE,
            )

    def verify(*, allowed_mountpoints: set[str] | None = None) -> DiskIdentity:
        return validate_target(
            expected, run=inventory_run, allowed_mountpoints=allowed_mountpoints
        )

    def emit(stage: str, percent: int, message: str) -> None:
        if progress is not None:
            progress(stage, percent, message)

    emit("preflight", 2, "Проверка выбранного системного диска и защиты данных.")
    verify()

    emit("partitioning", 5, "Разметка выбранного системного диска и создание файловых систем.")
    partitioner(
        expected,
        boot_mode=config.boot_mode,
        confirmed=True,
        confirmation_text=expected.path,
        revalidate=verify,
        run=command_run,
    )

    emit("debian", 10, "Установка Debian 13 и настройка системы.")
    bootstrapper(
        expected,
        config,
        revalidate=verify,
        run=command_run,
        progress=lambda percent, message: emit("provisioning", percent, message),
    )

    emit("complete", 100, "Debian и все службы SMBKDV OS установлены.")
    return {
        "protocol": 1,
        "ok": True,
        "action": "install",
        "identity": expected.to_dict(),
        "message": "Debian 13, SMB Manager, Samba, disk agent and SMBKDV dashboard are installed. Remove the ISO and reboot.",
    }


def _send(connection: socket.socket, payload: dict[str, Any]) -> None:
    connection.sendall(json.dumps(payload, separators=(",", ":")).encode("utf-8") + b"\n")


def serve(path: str = SOCKET_PATH) -> None:
    from pathlib import Path
    import os
    import stat

    socket_path = Path(path)
    socket_path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    if socket_path.exists() or socket_path.is_symlink():
        info = socket_path.lstat()
        if not stat.S_ISSOCK(info.st_mode):
            raise RuntimeError("refusing to replace a non-socket path")
        socket_path.unlink()

    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(socket_path))
    os.chmod(socket_path, 0o666)
    server.listen(2)
    try:
        while True:
            connection, _ = server.accept()
            with connection:
                connection.settimeout(3600)
                try:
                    if not _authorized_peer(connection):
                        raise PermissionError("client is not authorized")
                    chunks = bytearray()
                    while len(chunks) <= MAX_REQUEST:
                        part = connection.recv(min(4096, MAX_REQUEST + 1 - len(chunks)))
                        if not part:
                            break
                        chunks.extend(part)
                        if b"\n" in part:
                            break
                    if len(chunks) > MAX_REQUEST or b"\n" not in chunks:
                        raise InstallRequestError("request is too large or not newline-terminated")
                    request = json.loads(bytes(chunks).split(b"\n", 1)[0].decode("utf-8", errors="replace"))

                    def progress(stage: str, percent: int, message: str) -> None:
                        print(f"[{percent:3d}%] [{stage}] {message}", flush=True)
                        try:
                            _send(connection, {"protocol": 1, "event": "stage", "stage": stage,
                                               "percent": percent, "message": message})
                        except OSError:
                            # A disconnected GUI must not interrupt a confirmed install.
                            pass

                    result = execute_install_request(request, progress=progress)
                    try:
                        _send(connection, result)
                    except OSError:
                        pass
                except Exception as exc:
                    print(f"[installer-error] {exc}", flush=True)
                    traceback.print_exc()
                    try:
                        _send(connection, {"protocol": 1, "ok": False, "error": str(exc)})
                    except OSError:
                        pass
    finally:
        server.close()
        try:
            socket_path.unlink()
        except FileNotFoundError:
            pass


if __name__ == "__main__":
    serve()
