#!/usr/bin/env python3
"""Root-owned, read-only preflight service for the SMBKDV installer.

The protocol intentionally exposes one operation only: validating a previously
selected whole disk. No command, path, or destructive operation is accepted
from the client.
"""
from __future__ import annotations

import json
import os
import pwd
import re
import socket
import stat
import struct
from pathlib import Path
from typing import Any, Callable

from disk_guard import DiskIdentity, DiskSafetyError, validate_target

SOCKET_PATH = "/run/smbkdv-installer/installer.sock"
MAX_REQUEST = 16 * 1024
IDENTITY_FIELDS = {
    "path", "size_bytes", "model", "serial", "wwn", "major_minor",
}
WHOLE_DISK = re.compile(r"^/dev/(?:sd[a-z]+|vd[a-z]+|xvd[a-z]+|nvme\d+n\d+|mmcblk\d+)$")


def handle_request(
    payload: Any,
    *,
    run: Callable[..., str] | None = None,
    root_disks: set[str] | None = None,
    holders: Callable[[str], list[str]] | None = None,
) -> dict[str, Any]:
    """Validate a strict preflight request; never execute client-supplied commands."""
    if not isinstance(payload, dict) or set(payload) != {"protocol", "action", "identity"}:
        raise ValueError("request must contain exactly protocol, action, and identity")
    if type(payload["protocol"]) is not int or payload["protocol"] != 1 or payload["action"] != "preflight":
        raise ValueError("unsupported installer protocol or action")
    data = payload["identity"]
    if not isinstance(data, dict) or set(data) != IDENTITY_FIELDS:
        raise ValueError("disk identity has missing or unexpected fields")
    if not isinstance(data["path"], str) or not WHOLE_DISK.fullmatch(data["path"]):
        raise ValueError("target must be a supported whole-disk device")
    if type(data["size_bytes"]) is not int or data["size_bytes"] <= 0:
        raise ValueError("disk capacity must be a positive integer")
    for key in ("model", "serial", "wwn", "major_minor"):
        if not isinstance(data[key], str) or len(data[key]) > 256:
            raise ValueError(f"invalid disk identity field: {key}")
    if not data["major_minor"] or not (data["serial"] or data["wwn"]):
        raise ValueError("stable disk identity is required")

    expected = DiskIdentity(
        path=data["path"],
        size_bytes=data["size_bytes"],
        model=data["model"],
        serial=data["serial"],
        wwn=data["wwn"],
        major_minor=data["major_minor"],
    )
    kwargs: dict[str, Any] = {"run": run, "root_disks": root_disks}
    if holders is not None:
        kwargs["holders"] = holders
    current = validate_target(expected, **kwargs)
    return {
        "protocol": 1,
        "ok": True,
        "action": "preflight",
        "identity": current.to_dict(),
        "message": "Selected disk identity and safety checks passed. No disk changes were made.",
    }


def _authorized_peer(connection: socket.socket) -> bool:
    if not hasattr(socket, "SO_PEERCRED"):
        return False
    credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    _pid, uid, _gid = struct.unpack("3i", credentials)
    if uid == 0:
        return True
    try:
        return pwd.getpwuid(uid).pw_name == "smbkdv"
    except KeyError:
        return False


def serve(path: str = SOCKET_PATH) -> None:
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
    server.listen(8)
    try:
        while True:
            connection, _ = server.accept()
            with connection:
                connection.settimeout(5)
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
                        raise ValueError("request is too large or not newline-terminated")
                    request = json.loads(bytes(chunks).split(b"\n", 1)[0].decode("utf-8", errors="replace"))
                    response = handle_request(request)
                except (ValueError, UnicodeError, json.JSONDecodeError, DiskSafetyError, PermissionError, OSError) as exc:
                    response = {"protocol": 1, "ok": False, "error": str(exc)}
                connection.sendall(json.dumps(response, separators=(",", ":")).encode("utf-8") + b"\n")
    finally:
        server.close()
        try:
            socket_path.unlink()
        except FileNotFoundError:
            pass


if __name__ == "__main__":
    serve()
