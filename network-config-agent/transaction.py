#!/usr/bin/env python3
"""Crash-safe network configuration transactions."""
import base64
import fcntl
import json
import os
import re
import stat
import tempfile
import uuid
from pathlib import Path

from config import render_network_file

DEFAULT_CONFIG = Path("/etc/systemd/network/20-wired.network")
DEFAULT_STATE_DIR = Path("/var/lib/smb-network-config")
MAX_BACKUP_SIZE = 1024 * 1024


def fsync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def unlink_sync(path):
    path = Path(path)
    try:
        path.unlink()
    except FileNotFoundError:
        return
    fsync_directory(path.parent)


def atomic_write(path, content, mode=0o600):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".smbkdv-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
        fsync_directory(path.parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class NetworkTransaction:
    def __init__(self, config_path=DEFAULT_CONFIG, state_dir=DEFAULT_STATE_DIR):
        self.config_path = Path(config_path)
        self.state_dir = Path(state_dir)
        self.state_file = self.state_dir / "pending.json"
        self.lock_file = self.state_dir / "transaction.lock"

    def _locked(self):
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)

        info = os.lstat(self.state_dir)
        if not stat.S_ISDIR(info.st_mode):
            raise RuntimeError("Transaction state path is not a directory")

        os.chmod(self.state_dir, 0o700)

        flags = os.O_CREAT | os.O_RDWR
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW

        fd = os.open(self.lock_file, flags, 0o600)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            os.close(fd)
            raise RuntimeError("Transaction lock is not a regular file")

        os.fchmod(fd, 0o600)
        handle = os.fdopen(fd, "r+b")
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        return handle

    def _read_state(self):
        flags = os.O_RDONLY
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW

        try:
            fd = os.open(self.state_file, flags)
        except FileNotFoundError:
            return None

        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise RuntimeError("Transaction state is not a regular file")
            if info.st_size > MAX_BACKUP_SIZE * 2:
                raise RuntimeError("Transaction state is too large")

            with os.fdopen(fd, "r", encoding="utf-8") as handle:
                fd = -1
                state = json.load(handle)
        finally:
            if fd >= 0:
                os.close(fd)

        if not isinstance(state, dict):
            raise RuntimeError("Invalid transaction state")

        if set(state) != {"id", "config_existed", "backup"}:
            raise RuntimeError("Invalid transaction state fields")

        if not isinstance(state["id"], str) or not re.fullmatch(
            r"[0-9a-f]{32}", state["id"]
        ):
            raise RuntimeError("Invalid transaction ID")

        if type(state["config_existed"]) is not bool:
            raise RuntimeError("Invalid backup metadata")

        if not isinstance(state["backup"], str):
            raise RuntimeError("Invalid backup data")

        try:
            backup = base64.b64decode(state["backup"], validate=True)
        except (ValueError, TypeError):
            raise RuntimeError("Invalid backup encoding") from None

        if len(backup) > MAX_BACKUP_SIZE:
            raise RuntimeError("Network configuration backup is too large")

        if not state["config_existed"] and backup:
            raise RuntimeError("Unexpected backup data")

        return state

    def _read_original(self):
        try:
            info = os.lstat(self.config_path)
        except FileNotFoundError:
            return False, b""

        if not stat.S_ISREG(info.st_mode):
            raise RuntimeError("Network configuration is not a regular file")

        if info.st_size > MAX_BACKUP_SIZE:
            raise RuntimeError("Network configuration is too large")

        return True, self.config_path.read_bytes()

    def begin(self, config, transaction_id=None):
        rendered = render_network_file(config).encode("utf-8")

        if transaction_id is None:
            transaction_id = uuid.uuid4().hex
        elif not isinstance(transaction_id, str) or not re.fullmatch(
            r"[0-9a-f]{32}", transaction_id
        ):
            raise ValueError("Invalid transaction ID")

        lock = self._locked()
        try:
            if self._read_state() is not None:
                raise RuntimeError("A network transaction is already pending")

            existed, original = self._read_original()

            state = {
                "id": transaction_id,
                "config_existed": existed,
                "backup": base64.b64encode(original).decode("ascii"),
            }

            atomic_write(
                self.state_file,
                json.dumps(state, separators=(",", ":")).encode("utf-8"),
            )
            atomic_write(self.config_path, rendered, 0o644)
            return transaction_id
        finally:
            lock.close()

    def confirm(self, transaction_id):
        lock = self._locked()
        try:
            state = self._read_state()
            if state is None or state["id"] != transaction_id:
                raise ValueError("No matching pending transaction")
            unlink_sync(self.state_file)
            return True
        finally:
            lock.close()

    def restore_pending(self, transaction_id=None):
        """Restore the original file but keep state for retry after failures."""
        lock = self._locked()
        try:
            state = self._read_state()
            if state is None:
                return False

            if transaction_id is not None and state["id"] != transaction_id:
                raise ValueError("Transaction ID does not match")

            if state["config_existed"]:
                original = base64.b64decode(state["backup"], validate=True)
                atomic_write(self.config_path, original, 0o644)
            else:
                unlink_sync(self.config_path)

            return True
        finally:
            lock.close()

    def finish_rollback(self, transaction_id=None):
        """Remove pending state only after restored services are operational."""
        lock = self._locked()
        try:
            state = self._read_state()
            if state is None:
                return False

            if transaction_id is not None and state["id"] != transaction_id:
                raise ValueError("Transaction ID does not match")

            unlink_sync(self.state_file)
            return True
        finally:
            lock.close()

    def rollback(self, transaction_id=None):
        """Backward-compatible restore-and-finish operation."""
        if not self.restore_pending(transaction_id):
            return False
        self.finish_rollback(transaction_id)
        return True
