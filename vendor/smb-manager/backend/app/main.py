import grp
import http.client
import json
import os
import re
import socket
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, model_validator

DATA_ROOT = Path(os.getenv("DATA_ROOT", "/srv/samba"))
ADDITIONAL_DATA_ROOTS = [
    Path(value).expanduser()
    for value in os.getenv("ADDITIONAL_DATA_ROOTS", "").split(":")
    if value.strip()
]
STATE_FILE = Path(os.getenv("STATE_FILE", "/state/state.json"))
SMB_CONF = Path("/etc/samba/smb.conf")
SHARES_CONF = Path("/etc/samba/shares.conf")
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "change-me-now")
SERVER_NAME = os.getenv("SMB_SERVER_NAME", "SMB-SERVER")
DISK_AGENT_SOCKET = os.getenv("DISK_AGENT_SOCKET", "/run/smb-disk-agent/agent.sock")
STORAGE_ROOTS_FILE = Path(os.getenv("STORAGE_ROOTS_FILE", "/state/storage-roots.json"))
MANAGED_MOUNT_ROOT = Path("/mnt/smb-manager")

USER_RE = re.compile(r"^[a-zA-Z0-9._-]{1,32}$")
SHARE_RE = re.compile(r"^[a-zA-Z0-9._-]{1,64}$")
GROUP_RE = re.compile(r"^[a-zA-Z0-9._-]{1,32}$")


class UserCreate(BaseModel):
    username: str
    password: str = Field(min_length=4, max_length=128)
    password_confirm: str = Field(min_length=4, max_length=128)

    @model_validator(mode="after")
    def passwords_match(self):
        if self.password != self.password_confirm:
            raise ValueError("Пароли не совпадают")
        return self


class DiskPrepare(BaseModel):
    device: str
    expected_serial: str = Field(min_length=1, max_length=256)
    expected_maj_min: str = Field(min_length=3, max_length=32)
    expected_size: int = Field(gt=0)
    confirm: str

class DiskReformat(BaseModel):
    device: str
    partition: str
    expected_serial: str = Field(min_length=1, max_length=256)
    expected_maj_min: str = Field(min_length=3, max_length=32)
    expected_size: int = Field(gt=0)
    expected_uuid: str = Field(min_length=8, max_length=64)
    confirm: str


class DiskMountExisting(BaseModel):
    partition: str
    expected_uuid: str = Field(min_length=8, max_length=64)


class DiskUnmount(BaseModel):
    device: str
    expected_uuid: str = Field(min_length=8, max_length=64)


class RaidDisk(BaseModel):
    device: str
    expected_serial: str = Field(min_length=1, max_length=256)
    expected_maj_min: str = Field(min_length=3, max_length=32)
    expected_size: int = Field(gt=0)


class RaidCreate(BaseModel):
    level: Literal["raid0", "raid1"]
    name: str = Field(min_length=1, max_length=24, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,23}$")
    disks: list[RaidDisk] = Field(min_length=2, max_length=8)
    confirm: str


class RaidMount(BaseModel):
    device: str
    expected_uuid: str = Field(min_length=8, max_length=64)


class RaidReplace(BaseModel):
    array: str
    expected_array_uuid: str = Field(min_length=8, max_length=64)
    old_member: str | None = None
    new_disk: RaidDisk
    confirm: str


class GroupCreate(BaseModel):
    name: str


class GroupMemberChange(BaseModel):
    username: str


class PasswordChange(BaseModel):
    password: str = Field(min_length=4, max_length=128)
    password_confirm: str = Field(min_length=4, max_length=128)

    @model_validator(mode="after")
    def passwords_match(self):
        if self.password != self.password_confirm:
            raise ValueError("Пароли не совпадают")
        return self


class ShareCreate(BaseModel):
    name: str
    storage: str = "primary"
    path: str = ""
    comment: str = ""
    guest: bool = False
    guest_access: Literal["RO", "RW"] = "RO"


class AccessChange(BaseModel):
    username: str
    access: Literal["RO", "RW"]
    recursive: bool = False
    inherit: bool = True


class GroupAccessChange(BaseModel):
    group: str
    access: Literal["RO", "RW"]
    recursive: bool = False
    inherit: bool = True


class ShareSettings(BaseModel):
    browseable: bool = True
    oplocks: bool = True
    level2_oplocks: bool = True
    strict_locking: bool = False
    create_mask: str = Field(default="0660", pattern=r"^0?[0-7]{3}$")
    directory_mask: str = Field(default="0770", pattern=r"^0?[0-7]{3}$")
    smb_encrypt: Literal["off", "desired", "required"] = "off"


app = FastAPI(title="SMB Manager", version="0.1.0")

FRONTEND_DIR = Path(os.getenv("FRONTEND_DIR", "/app/frontend"))
if (FRONTEND_DIR / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIR / "assets"), name="assets")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def auth(x_admin_token: str | None = Header(default=None)):
    if x_admin_token != ADMIN_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid admin token")


def read_disk_inventory():
    """Read the host-side, read-only disk inventory over its Unix socket."""
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        connection.settimeout(4)
        connection.connect(DISK_AGENT_SOCKET)
        connection.sendall(
            b"GET /v1/disks HTTP/1.1\r\n"
            b"Host: localhost\r\n"
            b"Connection: close\r\n\r\n"
        )
        response = http.client.HTTPResponse(connection)
        response.begin()
        if response.status != 200:
            raise HTTPException(503, "Disk inventory agent returned an error")
        payload = response.read(2 * 1024 * 1024 + 1)
        if len(payload) > 2 * 1024 * 1024:
            raise HTTPException(503, "Disk inventory response is too large")
        data = json.loads(payload)
        if (
            not isinstance(data, dict)
            or data.get("schema_version") != 1
            or not isinstance(data.get("devices"), list)
        ):
            raise HTTPException(503, "Disk inventory response has an unsupported format")
        return data
    except HTTPException:
        raise
    except (OSError, ValueError, http.client.HTTPException, json.JSONDecodeError) as exc:
        raise HTTPException(503, "Disk inventory agent is unavailable") from exc
    finally:
        connection.close()


def prepare_host_disk(data):
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        connection.settimeout(240)
        connection.connect(DISK_AGENT_SOCKET)
        body = json.dumps(data, separators=(",", ":")).encode("utf-8")
        request = (
            b"POST /v1/disks/prepare HTTP/1.1\r\n"
            b"Host: localhost\r\n"
            b"Content-Type: application/json\r\n"
            + f"Content-Length: {len(body)}\r\n".encode("ascii")
            + b"Connection: close\r\n\r\n"
            + body
        )
        connection.sendall(request)
        response = http.client.HTTPResponse(connection)
        response.begin()
        payload = response.read(65536)
        result = json.loads(payload or b"{}")
        if response.status != 200:
            status = response.status if 400 <= response.status < 500 else 503
            raise HTTPException(status, result.get("message", "Disk agent operation failed"))
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise HTTPException(503, "Disk agent returned an invalid operation result")
        return result
    except HTTPException:
        raise
    except (OSError, ValueError, http.client.HTTPException, json.JSONDecodeError) as exc:
        raise HTTPException(503, "Disk management agent is unavailable") from exc
    finally:
        connection.close()


def reformat_host_disk(data):
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        connection.settimeout(300)
        connection.connect(DISK_AGENT_SOCKET)
        body = json.dumps(data, separators=(",", ":")).encode("utf-8")
        request = (
            b"POST /v1/disks/reformat HTTP/1.1\r\n"
            b"Host: localhost\r\n"
            b"Content-Type: application/json\r\n"
            + f"Content-Length: {len(body)}\r\n".encode("ascii")
            + b"Connection: close\r\n\r\n"
            + body
        )
        connection.sendall(request)
        response = http.client.HTTPResponse(connection)
        response.begin()
        payload = response.read(65536)
        result = json.loads(payload or b"{}")
        if response.status != 200:
            status = response.status if 400 <= response.status < 500 else 503
            raise HTTPException(status, result.get("message", "Disk agent reformat failed"))
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise HTTPException(503, "Disk agent returned an invalid reformat result")
        return result
    except HTTPException:
        raise
    except (OSError, ValueError, http.client.HTTPException, json.JSONDecodeError) as exc:
        raise HTTPException(503, "Disk management agent is unavailable") from exc
    finally:
        connection.close()



def disk_agent_request_path(operation):
    """Return the host disk-agent HTTP path for a supported operation."""
    if operation in {"raid/create", "raid/mount", "raid/unmount", "raid/replace"}:
        return f"/v1/{operation}"
    return f"/v1/disks/{operation}"


def call_disk_agent(operation, data, timeout=120):
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        connection.settimeout(timeout)
        connection.connect(DISK_AGENT_SOCKET)
        body = json.dumps(data, separators=(",", ":")).encode("utf-8")
        request = (
            f"POST {disk_agent_request_path(operation)} HTTP/1.1\r\n".encode("ascii")
            + b"Host: localhost\r\nContent-Type: application/json\r\n"
            + f"Content-Length: {len(body)}\r\n".encode("ascii")
            + b"Connection: close\r\n\r\n" + body
        )
        connection.sendall(request)
        response = http.client.HTTPResponse(connection)
        response.begin()
        payload = response.read(65536)
        result = json.loads(payload or b"{}")
        if response.status != 200:
            status = response.status if 400 <= response.status < 500 else 503
            raise HTTPException(status, result.get("message", "Disk agent operation failed"))
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise HTTPException(503, "Disk agent returned an invalid operation result")
        return result
    except HTTPException:
        raise
    except (OSError, ValueError, http.client.HTTPException, json.JSONDecodeError) as exc:
        raise HTTPException(503, "Disk management agent is unavailable") from exc
    finally:
        connection.close()


def shares_using_managed_disk(state, storage_id, root):
    blocked = []
    for name, share in state.get("shares", {}).items():
        if not isinstance(share, dict):
            continue
        share_path = Path(str(share.get("path", "")))
        try:
            resolved = share_path.resolve()
        except OSError:
            resolved = share_path
        if share.get("storage") == storage_id or resolved == root or root in resolved.parents:
            blocked.append(name)
    return sorted(blocked)

def replace_managed_storage(old_uuid, result):
    new_uuid = str(result.get("uuid", ""))
    expected_path = MANAGED_MOUNT_ROOT / new_uuid
    if (not re.fullmatch(r"[A-Fa-f0-9-]{8,64}", new_uuid)
            or result.get("mountpoint") != str(expected_path)
            or result.get("old_uuid") != old_uuid):
        raise HTTPException(503, "Disk agent returned an invalid reformat identity")
    try:
        records = json.loads(STORAGE_ROOTS_FILE.read_text())
        if not isinstance(records, list):
            raise HTTPException(500, "Storage configuration has an unsupported format")
    except FileNotFoundError as exc:
        raise HTTPException(409, "Managed storage record is missing") from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(500, "Unable to read storage configuration") from exc

    matches = [
        index for index, item in enumerate(records)
        if isinstance(item, dict) and item.get("uuid") == old_uuid
    ]
    if len(matches) != 1 or any(
        isinstance(item, dict) and item.get("uuid") == new_uuid for item in records
    ):
        raise HTTPException(409, "Managed storage identity is ambiguous")
    previous = records[matches[0]]
    records[matches[0]] = {
        "uuid": new_uuid,
        "device": result.get("device"),
        "path": str(expected_path),
        "name": previous.get("name") or f"Диск {result.get('serial') or new_uuid[:8]}",
        "filesystem": "ext4",
    }
    STORAGE_ROOTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = STORAGE_ROOTS_FILE.with_suffix(".tmp")
    temporary.write_text(json.dumps(records, ensure_ascii=False, indent=2))
    temporary.replace(STORAGE_ROOTS_FILE)


def ensure_no_active_smb_clients():
    try:
        result = subprocess.run(
            ["smbstatus", "--json"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HTTPException(503, "Unable to verify active SMB connections; refusing disk reformat") from exc
    if result.returncode != 0:
        raise HTTPException(503, "smbstatus failed; refusing disk reformat")
    try:
        status = json.loads(result.stdout)
    except ValueError as exc:
        raise HTTPException(503, "smbstatus returned invalid JSON; refusing disk reformat") from exc
    if not isinstance(status, dict) or any(
        not isinstance(status.get(key), dict)
        for key in ("sessions", "tcons", "open_files")
    ):
        raise HTTPException(503, "smbstatus response is incomplete; refusing disk reformat")

    sessions = status["sessions"]
    shares = status["tcons"]
    open_files = status["open_files"]
    if sessions or shares or open_files:
        raise HTTPException(
            409,
            "Disconnect all SMB clients before reformatting "
            f"(sessions: {len(sessions)}, share connections: {len(shares)}, open files: {len(open_files)})",
        )


def load_state():
    if not STATE_FILE.exists():
        return {"users": [], "shares": {}, "groups": []}
    try:
        return json.loads(STATE_FILE.read_text())
    except Exception:
        return {"users": [], "shares": {}}


def save_state(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2))
    tmp.replace(STATE_FILE)


def validate_user(username):
    if not USER_RE.fullmatch(username):
        raise HTTPException(400, "Invalid username")


def validate_group(name):
    if not GROUP_RE.fullmatch(name):
        raise HTTPException(400, "Invalid group name")


def validate_share(name):
    if not SHARE_RE.fullmatch(name):
        raise HTTPException(400, "Invalid share name")


def managed_storage_roots():
    try:
        records = json.loads(STORAGE_ROOTS_FILE.read_text())
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        return []
    result = []
    if not isinstance(records, list):
        return result
    for item in records:
        if not isinstance(item, dict):
            continue
        uuid = str(item.get("uuid", ""))
        if not re.fullmatch(r"[A-Fa-f0-9-]{8,64}", uuid):
            continue
        root = MANAGED_MOUNT_ROOT / uuid
        if str(item.get("path", "")) != str(root):
            continue
        name = str(item.get("name") or f"Хранилище {uuid[:8]}")
        result.append((f"disk-{uuid}", name, root))
    return result


def configured_roots():
    roots = [("primary", "Основное хранилище", DATA_ROOT)]
    for index, root in enumerate(ADDITIONAL_DATA_ROOTS):
        roots.append((f"extra-{index}", root.name or str(root), root))
    roots.extend(managed_storage_roots())
    return roots


def save_managed_storage(result):
    uuid = str(result.get("uuid", ""))
    expected_path = MANAGED_MOUNT_ROOT / uuid
    if not re.fullmatch(r"[A-Fa-f0-9-]{8,64}", uuid) or result.get("mountpoint") != str(expected_path):
        raise HTTPException(503, "Disk agent returned an invalid mount identity")
    try:
        records = json.loads(STORAGE_ROOTS_FILE.read_text())
        if not isinstance(records, list):
            records = []
    except FileNotFoundError:
        records = []
    except (OSError, ValueError) as exc:
        raise HTTPException(500, "Unable to read storage configuration") from exc
    if not any(isinstance(item, dict) and item.get("uuid") == uuid for item in records):
        serial = result.get("serial")
        records.append({
            "uuid": uuid,
            "device": result.get("device"),
            "path": str(expected_path),
            "name": result.get("name") or (f"Диск {serial}" if serial else f"Диск {uuid[:8]}"),
            "filesystem": result.get("filesystem", "ext4"),
            "type": "raid" if result.get("raid_level") else "disk",
        })
    STORAGE_ROOTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = STORAGE_ROOTS_FILE.with_suffix(".tmp")
    temporary.write_text(json.dumps(records, ensure_ascii=False, indent=2))
    temporary.replace(STORAGE_ROOTS_FILE)


def available_roots():
    result = []
    for storage_id, name, configured_root in configured_roots():
        root = configured_root.resolve()
        if storage_id != "primary" and not os.path.ismount(root):
            continue
        if not root.is_dir():
            continue
        result.append({
            "id": storage_id,
            "name": name,
            "path": str(root),
            "available": True,
        })
    return result


def _unescape_mountinfo(value: str) -> str:
    """Decode the octal escapes used for paths in /proc/self/mountinfo."""
    return re.sub(
        r"\\([0-7]{3})",
        lambda match: chr(int(match.group(1), 8)),
        value,
    )


def _mount_details(path: Path):
    """Return the most specific container-visible mount containing path."""
    matches = []
    try:
        lines = Path("/proc/self/mountinfo").read_text().splitlines()
    except OSError:
        return None

    for line in lines:
        try:
            left, right = line.split(" - ", 1)
            fields = left.split()
            filesystem_fields = right.split()
            if len(fields) < 5 or len(filesystem_fields) < 2:
                continue
            mountpoint = Path(_unescape_mountinfo(fields[4]))
            if path == mountpoint or mountpoint in path.parents:
                matches.append({
                    "mount_target": str(mountpoint),
                    "mount_source": _unescape_mountinfo(filesystem_fields[1]),
                    "filesystem": filesystem_fields[0],
                    "device_id": fields[2],
                    "is_mountpoint": path == mountpoint,
                    "mount_root": _unescape_mountinfo(fields[3]),
                })
        except (ValueError, IndexError):
            continue

    return max(matches, key=lambda item: len(item["mount_target"])) if matches else None


def storage_statistics():
    """Report configured roots, including unavailable additional mounts."""
    checked_at = datetime.now(timezone.utc).isoformat()
    result = []

    for storage_id, name, configured_root in configured_roots():
        item = {
            "id": storage_id,
            "name": name,
            "path": str(configured_root),
            "available": False,
            "reason": None,
            "filesystem": None,
            "mount_target": None,
            "mount_source": None,
            "device_id": None,
            "is_mountpoint": False,
            "total_bytes": None,
            "used_bytes": None,
            "free_bytes": None,
            "available_bytes": None,
            "used_percent": None,
            "checked_at": checked_at,
        }

        try:
            root = configured_root.resolve()
            if not root.is_dir():
                item["reason"] = "Каталог хранилища отсутствует"
                result.append(item)
                continue
            if storage_id != "primary" and not os.path.ismount(root):
                item["reason"] = "Точка монтирования отсутствует"
                result.append(item)
                continue

            mount = _mount_details(root)
            if mount:
                item.update(mount)

            stats = os.statvfs(root)
            block_size = stats.f_frsize or stats.f_bsize
            total_bytes = stats.f_blocks * block_size
            free_bytes = stats.f_bfree * block_size
            available_bytes = stats.f_bavail * block_size
            used_bytes = max(0, total_bytes - free_bytes)

            item.update({
                "available": True,
                "reason": None,
                "total_bytes": total_bytes,
                "used_bytes": used_bytes,
                "free_bytes": free_bytes,
                "available_bytes": available_bytes,
                "used_percent": round(used_bytes * 100 / (used_bytes + available_bytes), 1)
                    if used_bytes + available_bytes else 0,
            })
        except OSError:
            item["reason"] = "Не удалось прочитать файловую систему"

        result.append(item)

    return result


def safe_path(relative_or_empty: str, fallback_name: str, storage_id: str = "primary") -> Path:
    selected = next(
        ((name, root) for key, name, root in configured_roots() if key == storage_id),
        None,
    )
    if selected is None:
        raise HTTPException(400, "Unknown storage")
    _, configured_root = selected
    root = configured_root.resolve()
    if storage_id != "primary" and not os.path.ismount(root):
        raise HTTPException(409, "Selected storage is not mounted")
    raw = relative_or_empty.strip() or fallback_name
    relative = Path(raw)
    if not relative.is_absolute() and ".." in relative.parts:
        raise HTTPException(400, "Path must not contain parent traversal")
    target = relative.resolve() if relative.is_absolute() else (root / relative).resolve()
    if target != root and root not in target.parents:
        raise HTTPException(400, "Path must be inside selected storage")
    return target


def run(cmd, input_text=None, check=True):
    return subprocess.run(
        cmd, input=input_text, text=True, capture_output=True, check=check
    )


def user_exists(username):
    return subprocess.run(
        ["id", "-u", username], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    ).returncode == 0


def allocate_group_gid():
    used = {item.gr_gid for item in grp.getgrall()}
    for gid in range(30000, 60000):
        if gid not in used:
            return gid
    raise HTTPException(500, "No free GID available in the managed group range")


def system_group_exists(name):
    try:
        grp.getgrnam(name)
        return True
    except KeyError:
        return False


def managed_groups(state):
    result = []
    for item in state.get("groups", []):
        name = item.get("name") if isinstance(item, dict) else item
        if not name:
            continue
        try:
            system_group = grp.getgrnam(name)
        except KeyError:
            result.append({"name": name, "gid": item.get("gid") if isinstance(item, dict) else None, "members": item.get("members", []) if isinstance(item, dict) else [], "available": False})
            continue
        result.append({
            "name": name,
            "gid": system_group.gr_gid,
            "members": sorted(set(system_group.gr_mem)),
            "available": True,
        })
    return result


def ensure_samba_user(username, password):
    if not user_exists(username):
        run(["useradd", "-M", "-s", "/usr/sbin/nologin", username])
    # smbpasswd -a creates/updates the Samba password database.
    p = subprocess.run(
        ["smbpasswd", "-a", "-s", username],
        input=f"{password}\n{password}\n",
        text=True,
        capture_output=True,
    )
    if p.returncode != 0:
        raise HTTPException(500, p.stderr.strip() or "smbpasswd failed")


def remove_samba_user(username):
    subprocess.run(["smbpasswd", "-x", username], capture_output=True, text=True)
    subprocess.run(["userdel", username], capture_output=True, text=True)


def apply_acl(
    path: Path,
    username: str,
    access: str,
    recursive: bool = False,
    inherit: bool = True,
):
    if not path.is_dir():
        raise HTTPException(400, "Share path is not a directory")

    # Capital X grants execute only to directories and files that were
    # already executable, avoiding accidental executable bits on documents.
    mode = "rwX" if access == "RW" else "r-X"
    command = ["setfacl"]
    if recursive:
        command.append("-R")
    command += ["-m", f"u:{username}:{mode}", str(path)]
    run(command)

    # Default ACLs belong to directories only. Apply them to every existing
    # directory when recursive mode is selected, so nested folders inherit too.
    default_mode = "rwx" if access == "RW" else "r-x"
    if recursive:
        directory_command = [
            "find", str(path), "-type", "d", "-exec", "setfacl"
        ]
        if inherit:
            directory_command += ["-m", f"d:u:{username}:{default_mode}", "{}", "+"]
        else:
            directory_command += ["-x", f"d:u:{username}", "{}", "+"]
        run(directory_command, check=inherit)
    elif inherit:
        run(["setfacl", "-m", f"d:u:{username}:{default_mode}", str(path)])
    else:
        run(["setfacl", "-x", f"d:u:{username}", str(path)], check=False)


def remove_acl(path: Path, username: str):
    # Removing a user from a share must also remove ACL entries previously
    # applied recursively, including default entries on nested directories.
    run(["setfacl", "-R", "-x", f"u:{username}", str(path)], check=False)
    run([
        "find", str(path), "-type", "d", "-exec", "setfacl",
        "-x", f"d:u:{username}", "{}", "+"
    ], check=False)


def apply_group_acl(
    path: Path,
    group: str,
    access: str,
    recursive: bool = False,
    inherit: bool = True,
):
    if not path.is_dir():
        raise HTTPException(400, "Share path is not a directory")

    mode = "rwX" if access == "RW" else "r-X"
    command = ["setfacl"]
    if recursive:
        command.append("-R")
    command += ["-m", f"g:{group}:{mode}", str(path)]
    run(command)

    default_mode = "rwx" if access == "RW" else "r-x"
    if recursive:
        directory_command = ["find", str(path), "-type", "d", "-exec", "setfacl"]
        if inherit:
            directory_command += ["-m", f"d:g:{group}:{default_mode}", "{}", "+"]
        else:
            directory_command += ["-x", f"d:g:{group}", "{}", "+"]
        run(directory_command, check=inherit)
    elif inherit:
        run(["setfacl", "-m", f"d:g:{group}:{default_mode}", str(path)])
    else:
        run(["setfacl", "-x", f"d:g:{group}", str(path)], check=False)


def remove_group_acl(path: Path, group: str):
    run(["setfacl", "-R", "-x", f"g:{group}", str(path)], check=False)
    run([
        "find", str(path), "-type", "d", "-exec", "setfacl",
        "-x", f"d:g:{group}", "{}", "+"
    ], check=False)


def render_shares(state):
    lines = []

    for name, share in state.get("shares", {}).items():
        path = share["path"]
        comment = share.get("comment", "")
        settings = share.get("settings", {})
        browseable = "yes" if settings.get("browseable", True) else "no"
        oplocks = "yes" if settings.get("oplocks", True) else "no"
        level2_oplocks = "yes" if settings.get("level2_oplocks", True) else "no"
        strict_locking = "yes" if settings.get("strict_locking", False) else "no"
        create_mask = settings.get("create_mask", "0660")
        directory_mask = settings.get("directory_mask", "0770")
        smb_encrypt = settings.get("smb_encrypt", "off")

        lines += [
            f"[{name}]",
            f"    path = {path}",
            f"    comment = {comment}",
            f"    browseable = {browseable}",
            "    inherit acls = yes",
            "    nt acl support = yes",
            f"    oplocks = {oplocks}",
            f"    level2 oplocks = {level2_oplocks}",
            f"    strict locking = {strict_locking}",
            f"    create mask = {create_mask}",
            f"    directory mask = {directory_mask}",
            f"    smb encrypt = {smb_encrypt}",
        ]

        if share.get("guest", False):
            guest_access = share.get("guest_access", "RO")
            lines += ["    guest ok = yes", "    guest only = yes"]
            if guest_access == "RW":
                lines += [
                    "    read only = no",
                    "    force user = nobody",
                    "    force group = nogroup",
                    f"    create mask = {create_mask}",
                    "    force create mode = 0000",
                    f"    directory mask = {directory_mask}",
                    "    force directory mode = 0000",
                ]
            else:
                lines.append("    read only = yes")
        else:
            access = share.get("access", {})
            group_access = share.get("group_access", {})
            rw = [u for u, a in access.items() if a == "RW"]
            ro = [u for u, a in access.items() if a == "RO"]
            rw_groups = [f"@{group}" for group, mode in group_access.items() if mode == "RW"]
            ro_groups = [f"@{group}" for group, mode in group_access.items() if mode == "RO"]
            valid = rw + ro + rw_groups + ro_groups
            write = rw + rw_groups
            lines += [
                "    read only = yes",
                f"    valid users = {' '.join(valid)}" if valid else "    valid users = nobody",
                f"    write list = {' '.join(write)}" if write else "    write list =",
            ]
        lines.append("")

    content = "\n".join(lines)
    SHARES_CONF.parent.mkdir(parents=True, exist_ok=True)
    temp_shares = SHARES_CONF.with_name(SHARES_CONF.name + ".tmp")
    temp_main = SMB_CONF.with_name(SMB_CONF.name + ".validate")
    try:
        temp_shares.write_text(content)
        main_content = SMB_CONF.read_text()
        include_line = f"include = {SHARES_CONF}"
        if include_line not in main_content:
            raise HTTPException(500, "SMB configuration does not include shares.conf")
        temp_main.write_text(main_content.replace(include_line, f"include = {temp_shares}"))
        test = subprocess.run(
            ["testparm", "-s", str(temp_main)],
            capture_output=True,
            text=True,
        )
        if test.returncode != 0:
            raise HTTPException(500, test.stderr[-2000:] or "Invalid Samba configuration")
        os.replace(temp_shares, SHARES_CONF)
    finally:
        temp_shares.unlink(missing_ok=True)
        temp_main.unlink(missing_ok=True)

    reload_result = subprocess.run(["pkill", "-HUP", "smbd"], capture_output=True, text=True)
    if reload_result.returncode not in (0, 1):
        raise HTTPException(500, "Samba configuration validated but smbd reload failed")

@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/api/info")
def info(_: None = Depends(auth)):
    return {"server_name": SERVER_NAME, "data_root": str(DATA_ROOT)}


@app.get("/api/storages")
def list_storages(_: None = Depends(auth)):
    return available_roots()


@app.get("/api/storages/stats")
def get_storage_statistics(_: None = Depends(auth)):
    return storage_statistics()


@app.get("/api/disks")
def list_disks(_: None = Depends(auth)):
    return read_disk_inventory()


@app.post("/api/raid/create")
def create_raid_endpoint(data: RaidCreate, _: None = Depends(auth)):
    payload = data.model_dump()
    result = call_disk_agent("raid/create", payload, timeout=900)
    save_managed_storage(result)
    return {**result, "storage_id": f"disk-{result['uuid']}"}


@app.post("/api/raid/mount")
def mount_raid_endpoint(data: RaidMount, _: None = Depends(auth)):
    result = call_disk_agent("raid/mount", data.model_dump(), timeout=180)
    save_managed_storage(result)
    return {**result, "storage_id": f"disk-{result['uuid']}"}


def managed_raid_device_matches(stored, selected, expected_uuid, raid_arrays):
    """Verify a selected RAID device against live inventory and its filesystem UUID.

    The stored device path may be stale after reboot: mdadm can assign a new
    /dev/mdN node while retaining the same array. The managed filesystem UUID
    plus the live inventory identity is authoritative, not the old path.
    """
    md_path_re = re.compile(r"^/dev/md(?:[0-9]+|/[A-Za-z0-9_.:-]+)$")
    for value in (stored, selected):
        if (
            not isinstance(value, str)
            or not md_path_re.fullmatch(value)
            or ".." in Path(value).parts
            or os.path.normpath(value) != value
        ):
            return False
    if (
        not isinstance(expected_uuid, str)
        or not re.fullmatch(r"[A-Fa-f0-9-]{8,64}", expected_uuid)
        or not isinstance(raid_arrays, list)
    ):
        return False

    selected_device = os.path.realpath(selected)
    selected_arrays = [
        item for item in raid_arrays
        if isinstance(item, dict)
        and isinstance(item.get("device"), str)
        and md_path_re.fullmatch(item["device"])
        and ".." not in Path(item["device"]).parts
        and os.path.normpath(item["device"]) == item["device"]
        and os.path.realpath(item["device"]) == selected_device
    ]
    return len(selected_arrays) == 1 and selected_arrays[0].get("uuid") == expected_uuid


@app.post("/api/raid/unmount")
def unmount_raid_endpoint(data: RaidMount, _: None = Depends(auth)):
    storage_id = f"disk-{data.expected_uuid}"
    expected_root = MANAGED_MOUNT_ROOT / data.expected_uuid
    try:
        records = json.loads(STORAGE_ROOTS_FILE.read_text())
    except FileNotFoundError as exc:
        raise HTTPException(409, "Selected RAID is not registered as managed storage") from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(500, "Unable to read storage configuration") from exc
    if not isinstance(records, list):
        raise HTTPException(500, "Storage configuration has an unsupported format")
    managed = [item for item in records if isinstance(item, dict) and item.get("uuid") == data.expected_uuid]
    if (
        len(managed) != 1
        or managed[0].get("path") != str(expected_root)
        or managed[0].get("type") != "raid"
        or not managed_raid_device_matches(
                managed[0].get("device"),
                data.device,
                data.expected_uuid,
                read_disk_inventory().get("raid_arrays"),
            )
    ):
        raise HTTPException(409, "Managed RAID identity does not match the selected array")
    blocked = shares_using_managed_disk(load_state(), storage_id, expected_root)
    if blocked:
        raise HTTPException(409, "Remove SMB shares using this RAID first: " + ", ".join(blocked))
    ensure_no_active_smb_clients()
    result = call_disk_agent("raid/unmount", data.model_dump(), timeout=180)
    records = [item for item in records if not (isinstance(item, dict) and item.get("uuid") == data.expected_uuid)]
    STORAGE_ROOTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = STORAGE_ROOTS_FILE.with_suffix(".tmp")
    temporary.write_text(json.dumps(records, ensure_ascii=False, indent=2))
    temporary.replace(STORAGE_ROOTS_FILE)
    return result


@app.post("/api/raid/replace")
def replace_raid_member_endpoint(data: RaidReplace, _: None = Depends(auth)):
    return call_disk_agent("raid/replace", data.model_dump(), timeout=600)


@app.post("/api/disks/prepare")
def prepare_disk_endpoint(data: DiskPrepare, _: None = Depends(auth)):
    result = prepare_host_disk(data.model_dump())
    save_managed_storage(result)
    return {
        **result,
        "storage_id": f"disk-{result['uuid']}",
    }


@app.post("/api/disks/mount-existing")
def mount_existing_disk_endpoint(data: DiskMountExisting, _: None = Depends(auth)):
    result = call_disk_agent("mount-existing", data.model_dump(), timeout=120)
    save_managed_storage(result)
    return {**result, "storage_id": f"disk-{result['uuid']}"}


@app.post("/api/disks/unmount")
def unmount_disk_endpoint(data: DiskUnmount, _: None = Depends(auth)):
    storage_id = f"disk-{data.expected_uuid}"
    try:
        records = json.loads(STORAGE_ROOTS_FILE.read_text())
    except FileNotFoundError as exc:
        raise HTTPException(409, "Selected disk is not registered as managed storage") from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(500, "Unable to read storage configuration") from exc
    if not isinstance(records, list):
        raise HTTPException(500, "Storage configuration has an unsupported format")
    managed = [item for item in records if isinstance(item, dict) and item.get("uuid") == data.expected_uuid]
    expected_root = MANAGED_MOUNT_ROOT / data.expected_uuid
    if len(managed) != 1 or managed[0].get("path") != str(expected_root) or managed[0].get("device") != data.device:
        raise HTTPException(409, "Managed disk identity does not match the selected device")
    blocked = shares_using_managed_disk(load_state(), storage_id, expected_root)
    if blocked:
        raise HTTPException(409, "Remove SMB shares using this disk first: " + ", ".join(blocked))
    ensure_no_active_smb_clients()
    result = call_disk_agent("unmount", data.model_dump(), timeout=120)
    records = [item for item in records if not (isinstance(item, dict) and item.get("uuid") == data.expected_uuid)]
    STORAGE_ROOTS_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary = STORAGE_ROOTS_FILE.with_suffix(".tmp")
    temporary.write_text(json.dumps(records, ensure_ascii=False, indent=2))
    temporary.replace(STORAGE_ROOTS_FILE)
    return result


@app.post("/api/disks/reformat")
def reformat_disk_endpoint(data: DiskReformat, _: None = Depends(auth)):
    old_uuid = data.expected_uuid
    storage_id = f"disk-{old_uuid}"
    try:
        records = json.loads(STORAGE_ROOTS_FILE.read_text())
    except FileNotFoundError as exc:
        raise HTTPException(409, "Selected disk is not registered as managed storage") from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(500, "Unable to read storage configuration") from exc

    managed = [
        item for item in records
        if isinstance(item, dict) and item.get("uuid") == old_uuid
    ] if isinstance(records, list) else []
    if len(managed) != 1:
        raise HTTPException(409, "Selected disk is not a uniquely registered managed storage")
    record = managed[0]
    expected_root = MANAGED_MOUNT_ROOT / old_uuid
    if record.get("path") != str(expected_root) or record.get("device") != data.device:
        raise HTTPException(409, "Managed disk identity does not match the selected device")

    state = load_state()
    blocked_shares = []
    for share_name, share in state.get("shares", {}).items():
        if not isinstance(share, dict):
            continue
        share_path = Path(str(share.get("path", "")))
        try:
            resolved_share = share_path.resolve()
        except OSError:
            resolved_share = share_path
        if share.get("storage") == storage_id or resolved_share == expected_root or expected_root in resolved_share.parents:
            blocked_shares.append(share_name)
    if blocked_shares:
        raise HTTPException(
            409,
            "Remove SMB shares using this disk before reformatting: " + ", ".join(sorted(blocked_shares)),
        )

    ensure_no_active_smb_clients()
    result = reformat_host_disk(data.model_dump())
    replace_managed_storage(old_uuid, result)
    return {
        **result,
        "storage_id": f"disk-{result['uuid']}",
    }


@app.get("/api/users")
def list_users(_: None = Depends(auth)):
    return load_state()["users"]


@app.post("/api/users")
def create_user(data: UserCreate, _: None = Depends(auth)):
    validate_user(data.username)
    state = load_state()
    if data.username in state["users"]:
        raise HTTPException(409, "User already exists")
    ensure_samba_user(data.username, data.password)
    state["users"].append(data.username)
    save_state(state)
    return {"username": data.username}


@app.put("/api/users/{username}/password")
def change_password(username: str, data: PasswordChange, _: None = Depends(auth)):
    validate_user(username)
    state = load_state()
    if username not in state["users"]:
        raise HTTPException(404, "User not found")
    ensure_samba_user(username, data.password)
    return {"ok": True}


@app.delete("/api/users/{username}")
def delete_user(username: str, _: None = Depends(auth)):
    validate_user(username)
    state = load_state()
    if username not in state["users"]:
        raise HTTPException(404, "User not found")
    for group in state.get("groups", []):
        if isinstance(group, dict):
            group["members"] = [member for member in group.get("members", []) if member != username]
    for share in state["shares"].values():
        share.get("access", {}).pop(username, None)
        path = safe_path(share["path"], "share", share.get("storage", "primary"))
        remove_acl(path, username)
    remove_samba_user(username)
    state["users"].remove(username)
    save_state(state)
    render_shares(state)
    return {"ok": True}


@app.get("/api/groups")
def list_groups(_: None = Depends(auth)):
    return managed_groups(load_state())


@app.post("/api/groups")
def create_group(data: GroupCreate, _: None = Depends(auth)):
    validate_group(data.name)
    state = load_state()
    groups = state.setdefault("groups", [])
    if any((item.get("name") if isinstance(item, dict) else item) == data.name for item in groups):
        raise HTTPException(409, "Group already exists")
    if system_group_exists(data.name):
        raise HTTPException(409, "A system group with this name already exists")
    try:
        gid = allocate_group_gid()
        run(["groupadd", "-g", str(gid), "--", data.name])
        groups.append({"name": data.name, "gid": gid, "members": []})
        save_state(state)
    except Exception as exc:
        subprocess.run(["groupdel", data.name], capture_output=True, text=True)
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(500, "Unable to create group") from exc
    return next(item for item in managed_groups(state) if item["name"] == data.name)


@app.delete("/api/groups/{name}")
def delete_group(name: str, _: None = Depends(auth)):
    validate_group(name)
    state = load_state()
    groups = state.setdefault("groups", [])
    entry = next((item for item in groups if (item.get("name") if isinstance(item, dict) else item) == name), None)
    if entry is None:
        raise HTTPException(404, "Managed group not found")
    try:
        system_group = grp.getgrnam(name)
    except KeyError:
        system_group = None
    if system_group and system_group.gr_mem:
        raise HTTPException(409, "Group still has members")
    assigned_shares = [
        share_name for share_name, share in state.get("shares", {}).items()
        if name in share.get("group_access", {})
    ]
    if assigned_shares:
        raise HTTPException(
            409,
            "Remove this group's access from SMB shares first: " + ", ".join(assigned_shares),
        )
    if system_group:
        result = subprocess.run(["groupdel", name], capture_output=True, text=True)
        if result.returncode:
            raise HTTPException(500, result.stderr.strip() or "groupdel failed")
    state["groups"] = [item for item in groups if (item.get("name") if isinstance(item, dict) else item) != name]
    save_state(state)
    return {"ok": True}


@app.post("/api/groups/{name}/members")
def add_group_member(name: str, data: GroupMemberChange, _: None = Depends(auth)):
    validate_group(name)
    validate_user(data.username)
    state = load_state()
    if data.username not in state["users"]:
        raise HTTPException(404, "User not found")
    entry = next((item for item in state.get("groups", []) if (item.get("name") if isinstance(item, dict) else item) == name), None)
    if entry is None:
        raise HTTPException(404, "Managed group not found")
    if not system_group_exists(name):
        raise HTTPException(409, "System group is unavailable")
    result = subprocess.run(["usermod", "-aG", name, data.username], capture_output=True, text=True)
    if result.returncode:
        raise HTTPException(500, result.stderr.strip() or "usermod failed")
    if isinstance(entry, str):
        entry = {"name": name, "gid": grp.getgrnam(name).gr_gid, "members": []}
        state["groups"] = [entry if item == name else item for item in state["groups"]]
    entry.setdefault("members", [])
    if data.username not in entry["members"]:
        entry["members"].append(data.username)
    save_state(state)
    return next(item for item in managed_groups(state) if item["name"] == name)


@app.delete("/api/groups/{name}/members/{username}")
def remove_group_member(name: str, username: str, _: None = Depends(auth)):
    validate_group(name)
    validate_user(username)
    state = load_state()
    entry = next((item for item in state.get("groups", []) if (item.get("name") if isinstance(item, dict) else item) == name), None)
    if entry is None:
        raise HTTPException(404, "Managed group not found")
    if not system_group_exists(name):
        raise HTTPException(409, "System group is unavailable")
    result = subprocess.run(["gpasswd", "-d", username, name], capture_output=True, text=True)
    if result.returncode:
        raise HTTPException(500, result.stderr.strip() or "gpasswd failed")
    if isinstance(entry, str):
        entry = {"name": name, "gid": grp.getgrnam(name).gr_gid, "members": []}
        state["groups"] = [entry if item == name else item for item in state["groups"]]
    entry["members"] = [member for member in entry.get("members", []) if member != username]
    save_state(state)
    return next(item for item in managed_groups(state) if item["name"] == name)


@app.get("/api/shares")
def list_shares(_: None = Depends(auth)):
    return load_state()["shares"]


@app.post("/api/shares")
def create_share(data: ShareCreate, _: None = Depends(auth)):
    validate_share(data.name)
    state = load_state()
    if data.name in state["shares"]:
        raise HTTPException(409, "Share already exists")
    path = safe_path(data.path, data.name, data.storage)
    path.mkdir(parents=True, exist_ok=True)

    if data.guest:
        if data.guest_access == "RW":
            path.chmod(0o777)

            nobody_uid = subprocess.run(
                ["id", "-u", "nobody"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()

            nobody_gid = subprocess.run(
                ["id", "-g", "nobody"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()

            os.chown(path, int(nobody_uid), int(nobody_gid))
        else:
            path.chmod(0o755)
    else:
        path.chmod(0o770)

    state["shares"][data.name] = {
        "path": str(path),
        "storage": data.storage,
        "comment": data.comment,
        "guest": data.guest,
        "guest_access": data.guest_access if data.guest else "RO",
        "access": {},
        "group_access": {},
        "settings": ShareSettings().model_dump(),
    }
    save_state(state)
    render_shares(state)
    return state["shares"][data.name] | {"name": data.name}


@app.delete("/api/shares/{name}")
def delete_share(name: str, _: None = Depends(auth)):
    validate_share(name)
    state = load_state()
    share = state["shares"].get(name)
    if not share:
        raise HTTPException(404, "Share not found")
    # Removing a share must never delete user data from disk.
    del state["shares"][name]
    save_state(state)
    render_shares(state)
    return {"ok": True}


@app.put("/api/shares/{name}/settings")
def update_share_settings(name: str, data: ShareSettings, _: None = Depends(auth)):
    validate_share(name)
    state = load_state()
    share = state["shares"].get(name)
    if not share:
        raise HTTPException(404, "Share not found")
    previous_settings = share.get("settings")
    share["settings"] = data.model_dump()
    try:
        save_state(state)
        render_shares(state)
    except Exception:
        if previous_settings is None:
            share.pop("settings", None)
        else:
            share["settings"] = previous_settings
        save_state(state)
        raise
    return share["settings"]


@app.put("/api/shares/{name}/access")
def set_access(name: str, data: AccessChange, _: None = Depends(auth)):
    validate_share(name)
    validate_user(data.username)
    state = load_state()
    share = state["shares"].get(name)
    if not share:
        raise HTTPException(404, "Share not found")
    if data.username not in state["users"]:
        raise HTTPException(404, "User not found")
    share.setdefault("access", {})[data.username] = data.access
    path = safe_path(share["path"], name, share.get("storage", "primary"))
    apply_acl(
        path,
        data.username,
        data.access,
        recursive=data.recursive,
        inherit=data.inherit,
    )
    save_state(state)
    render_shares(state)
    return share


@app.delete("/api/shares/{name}/access/{username}")
def remove_access(name: str, username: str, _: None = Depends(auth)):
    validate_share(name)
    validate_user(username)
    state = load_state()
    share = state["shares"].get(name)
    if not share:
        raise HTTPException(404, "Share not found")
    share.setdefault("access", {}).pop(username, None)
    path = safe_path(share["path"], name, share.get("storage", "primary"))
    remove_acl(path, username)
    save_state(state)
    render_shares(state)
    return share


@app.put("/api/shares/{name}/groups")
def set_group_access(name: str, data: GroupAccessChange, _: None = Depends(auth)):
    validate_share(name)
    validate_group(data.group)
    state = load_state()
    share = state["shares"].get(name)
    if not share:
        raise HTTPException(404, "Share not found")
    if share.get("guest", False):
        raise HTTPException(409, "Group permissions are not supported for guest shares")
    managed = any(
        (item.get("name") if isinstance(item, dict) else item) == data.group
        for item in state.get("groups", [])
    )
    if not managed:
        raise HTTPException(404, "Managed group not found")
    if not system_group_exists(data.group):
        raise HTTPException(409, "System group is unavailable")

    share.setdefault("group_access", {})[data.group] = data.access
    path = safe_path(share["path"], name, share.get("storage", "primary"))
    apply_group_acl(
        path,
        data.group,
        data.access,
        recursive=data.recursive,
        inherit=data.inherit,
    )
    save_state(state)
    render_shares(state)
    return share


@app.delete("/api/shares/{name}/groups/{group}")
def remove_group_access(name: str, group: str, _: None = Depends(auth)):
    validate_share(name)
    validate_group(group)
    state = load_state()
    share = state["shares"].get(name)
    if not share:
        raise HTTPException(404, "Share not found")
    group_access = share.setdefault("group_access", {})
    if group not in group_access:
        raise HTTPException(404, "Group access is not assigned to this share")
    group_access.pop(group)
    path = safe_path(share["path"], name, share.get("storage", "primary"))
    remove_group_acl(path, group)
    save_state(state)
    render_shares(state)
    return share


@app.get("/api/shares/{name}/acl")
def inspect_share_acl(
    name: str,
    recursive: bool = False,
    _: None = Depends(auth),
):
    """Read actual filesystem ACLs without changing permissions."""
    validate_share(name)
    state = load_state()
    share = state["shares"].get(name)
    if not share:
        raise HTTPException(404, "Share not found")

    root = safe_path(share["path"], name, share.get("storage", "primary"))
    if not root.is_dir():
        raise HTTPException(400, "Share path is not a directory")

    targets = [root]
    truncated = False
    if recursive:
        limit = 200
        for current, dirs, files in os.walk(root, followlinks=False):
            current_path = Path(current)
            dirs[:] = [
                entry for entry in dirs
                if not (current_path / entry).is_symlink()
            ]
            for entry in dirs + files:
                item = current_path / entry
                if item.is_symlink() or not (item.is_dir() or item.is_file()):
                    continue
                targets.append(item)
                if len(targets) >= limit:
                    truncated = True
                    break
            if truncated:
                break

    result = subprocess.run(
        ["getfacl", "-p", "--", *[str(item) for item in targets]],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise HTTPException(500, result.stderr.strip() or "getfacl failed")

    return {
        "path": str(root),
        "recursive": recursive,
        "entries_count": len(targets),
        "truncated": truncated,
        "acl": result.stdout,
    }



# File manager API. All paths are relative to a configured storage root.
import mimetypes
import shutil
from fastapi import File, UploadFile
from fastapi.responses import FileResponse


def file_storage_root(storage_id: str) -> Path:
    selected = next((root for key, _, root in configured_roots() if key == storage_id), None)
    if selected is None:
        raise HTTPException(400, "Unknown storage")
    root = selected.resolve()
    if storage_id != "primary" and not os.path.ismount(root):
        raise HTTPException(409, "Selected storage is not mounted")
    if not root.is_dir():
        raise HTTPException(404, "Storage is unavailable")
    return root


def safe_file_path(storage_id: str, relative_path: str = "") -> Path:
    root = file_storage_root(storage_id)
    raw = relative_path or ""
    if "\x00" in raw or "\\" in raw:
        raise HTTPException(400, "Invalid path")
    relative = Path(raw)
    if relative.is_absolute() or any(part == ".." for part in relative.parts):
        raise HTTPException(400, "Path must be relative to selected storage")
    current = root
    for part in relative.parts:
        if part in ("", "."):
            continue
        current = current / part
        if current.is_symlink():
            raise HTTPException(400, "Symbolic links are not accessible in file manager")
    target = current.resolve()
    if target != root and root not in target.parents:
        raise HTTPException(400, "Path must be inside selected storage")
    return target


def validate_file_name(name: str) -> str:
    if not name or name in (".", "..") or "/" in name or "\\" in name or "\x00" in name:
        raise HTTPException(400, "Invalid file name")
    if any(ord(char) < 32 for char in name):
        raise HTTPException(400, "File name contains control characters")
    if len(name) > 255:
        raise HTTPException(400, "File name is too long")
    return name


@app.get("/api/files/list")
def list_files(storage_id: str, path: str = "", _: None = Depends(auth)):
    directory = safe_file_path(storage_id, path)
    if not directory.exists() or not directory.is_dir():
        raise HTTPException(404, "Directory not found")
    items = []
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                # Do not expose symlinks or follow them into other directories.
                if entry.is_symlink():
                    continue
                try:
                    stat = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                is_dir = entry.is_dir(follow_symlinks=False)
                if not is_dir and not entry.is_file(follow_symlinks=False):
                    continue
                items.append({
                    "name": entry.name,
                    "type": "directory" if is_dir else "file",
                    "size": None if is_dir else stat.st_size,
                    "modified": stat.st_mtime,
                })
    except OSError as exc:
        raise HTTPException(403, "Unable to read directory") from exc
    items.sort(key=lambda item: (item["type"] != "directory", item["name"].casefold()))
    return {
        "storage_id": storage_id,
        "path": path,
        "parent": str(Path(path).parent) if path and Path(path).parent != Path(".") else "",
        "items": items,
    }


@app.post("/api/files/mkdir")
def create_directory(data: dict, _: None = Depends(auth)):
    storage_id = str(data.get("storage_id", ""))
    parent = safe_file_path(storage_id, str(data.get("path", "")))
    name = validate_file_name(str(data.get("name", "")))
    if not parent.is_dir():
        raise HTTPException(404, "Parent directory not found")
    target = safe_file_path(storage_id, str(Path(data.get("path", "")) / name))
    try:
        target.mkdir()
    except FileExistsError:
        raise HTTPException(409, "An item with this name already exists")
    except OSError as exc:
        raise HTTPException(403, "Unable to create directory") from exc
    return {"ok": True, "name": name}


@app.post("/api/files/rename")
def rename_file(data: dict, _: None = Depends(auth)):
    storage_id = str(data.get("storage_id", ""))
    source_rel = str(data.get("path", ""))
    new_name = validate_file_name(str(data.get("new_name", "")))
    source = safe_file_path(storage_id, source_rel)
    if source == file_storage_root(storage_id):
        raise HTTPException(400, "Storage root cannot be renamed")
    if not source.exists():
        raise HTTPException(404, "Item not found")
    if source.is_symlink():
        raise HTTPException(400, "Symbolic links cannot be renamed")
    target = safe_file_path(storage_id, str(Path(source_rel).parent / new_name))
    if target.exists():
        raise HTTPException(409, "An item with this name already exists")
    try:
        source.rename(target)
    except OSError as exc:
        raise HTTPException(403, "Unable to rename item") from exc
    return {"ok": True, "name": new_name}


@app.delete("/api/files/delete")
def delete_file(storage_id: str, path: str, _: None = Depends(auth)):
    target = safe_file_path(storage_id, path)
    if target == file_storage_root(storage_id):
        raise HTTPException(400, "Storage root cannot be deleted")
    if not target.exists():
        raise HTTPException(404, "Item not found")
    if target.is_symlink():
        raise HTTPException(400, "Symbolic links cannot be deleted through file manager")
    try:
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
    except OSError as exc:
        raise HTTPException(403, "Unable to delete item") from exc
    return {"ok": True}


@app.post("/api/files/upload")
async def upload_file(
    storage_id: str,
    path: str = "",
    file: UploadFile = File(...),
    _: None = Depends(auth),
):
    directory = safe_file_path(storage_id, path)
    if not directory.is_dir():
        raise HTTPException(404, "Destination directory not found")
    filename = validate_file_name(file.filename or "")
    target = safe_file_path(storage_id, str(Path(path) / filename))
    if target.exists():
        raise HTTPException(409, "An item with this name already exists")
    try:
        # Exclusive creation prevents accidental overwrite and inherits the
        # destination directory's default ACLs on supported POSIX filesystems.
        with target.open("xb") as output:
            while chunk := await file.read(1024 * 1024):
                output.write(chunk)
    except FileExistsError:
        raise HTTPException(409, "An item with this name already exists")
    except OSError as exc:
        target.unlink(missing_ok=True)
        raise HTTPException(403, "Unable to save uploaded file") from exc
    finally:
        await file.close()
    return {"ok": True, "name": filename, "size": target.stat().st_size}


@app.get("/api/files/download")
def download_file(storage_id: str, path: str, _: None = Depends(auth)):
    target = safe_file_path(storage_id, path)
    if not target.is_file() or target.is_symlink():
        raise HTTPException(404, "File not found")
    media_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    return FileResponse(target, media_type=media_type, filename=target.name)




def _copy_file_entry(source: Path, destination: Path):
    """Copy a regular file or directory without following symbolic links."""
    try:
        info = source.lstat()
    except OSError as exc:
        raise HTTPException(403, "Unable to inspect source item") from exc
    if source.is_symlink() or not (source.is_file() or source.is_dir()):
        raise HTTPException(400, "Symbolic links and special files cannot be transferred")
    if source.is_file():
        try:
            shutil.copy2(source, destination, follow_symlinks=False)
        except OSError as exc:
            raise HTTPException(403, "Unable to copy file") from exc
        return
    try:
        destination.mkdir()
        with os.scandir(source) as entries:
            for entry in entries:
                child_source = source / entry.name
                child_destination = destination / entry.name
                if entry.is_symlink():
                    raise HTTPException(400, "Directories containing symbolic links cannot be transferred")
                child_info = entry.stat(follow_symlinks=False)
                _copy_file_entry(child_source, child_destination)
        shutil.copystat(source, destination, follow_symlinks=False)
    except Exception:
        if destination.exists():
            shutil.rmtree(destination, ignore_errors=True)
        raise


class FileTransfer(BaseModel):
    source_storage_id: str
    source_path: str
    destination_storage_id: str
    destination_path: str = ""
    operation: Literal["copy", "move"]


@app.post("/api/files/transfer")
def transfer_file(data: FileTransfer, _: None = Depends(auth)):
    source = safe_file_path(data.source_storage_id, data.source_path)
    source_root = file_storage_root(data.source_storage_id)
    destination_dir = safe_file_path(data.destination_storage_id, data.destination_path)

    if source == source_root:
        raise HTTPException(400, "Storage root cannot be transferred")
    if not source.exists():
        raise HTTPException(404, "Source item not found")
    if source.is_symlink() or not (source.is_file() or source.is_dir()):
        raise HTTPException(400, "Symbolic links and special files cannot be transferred")
    if not destination_dir.is_dir():
        raise HTTPException(404, "Destination directory not found")

    # Prevent copying/moving a directory into itself or one of its descendants.
    if source.is_dir() and data.source_storage_id == data.destination_storage_id:
        resolved_destination = destination_dir.resolve()
        if resolved_destination == source or source in resolved_destination.parents:
            raise HTTPException(400, "Cannot transfer a directory into itself")

    destination = safe_file_path(
        data.destination_storage_id,
        str(Path(data.destination_path) / source.name),
    )
    if destination.exists() or destination.is_symlink():
        raise HTTPException(409, "An item with this name already exists")

    # Validate the complete tree before creating anything; never follow links.
    if source.is_dir():
        for current, dirs, files in os.walk(source, followlinks=False):
            current_path = Path(current)
            for name in dirs + files:
                candidate = current_path / name
                if candidate.is_symlink() or not (candidate.is_file() or candidate.is_dir()):
                    raise HTTPException(400, "Source contains symbolic links or special files")

    same_filesystem = os.stat(source).st_dev == os.stat(destination_dir).st_dev
    if data.operation == "move" and same_filesystem:
        try:
            source.rename(destination)
        except OSError as exc:
            raise HTTPException(403, "Unable to move item") from exc
        return {"ok": True, "operation": "move", "name": source.name}

    try:
        _copy_file_entry(source, destination)
        if data.operation == "move":
            try:
                if source.is_dir():
                    shutil.rmtree(source)
                else:
                    source.unlink()
            except OSError:
                if destination.is_dir():
                    shutil.rmtree(destination, ignore_errors=True)
                else:
                    destination.unlink(missing_ok=True)
                raise
    except HTTPException:
        if destination.exists():
            if destination.is_dir():
                shutil.rmtree(destination, ignore_errors=True)
            else:
                destination.unlink(missing_ok=True)
        raise
    except OSError as exc:
        if destination.exists():
            if destination.is_dir():
                shutil.rmtree(destination, ignore_errors=True)
            else:
                destination.unlink(missing_ok=True)
        raise HTTPException(403, "Unable to complete file transfer") from exc

    return {"ok": True, "operation": data.operation, "name": source.name}


@app.post("/api/reload")
def reload_config(_: None = Depends(auth)):
    render_shares(load_state())
    return {"ok": True}


@app.get("/{full_path:path}", include_in_schema=False)
def frontend_fallback(full_path: str):
    # Keep unknown API endpoints as real 404 responses instead of returning the SPA.
    if full_path == "api" or full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="Not found")

    # The OTA health probe requests /. Do not report the updated SMB Manager
    # healthy until the host disk agent and its mdadm dependency are ready.
    if not full_path:
        disk_status = read_disk_inventory()
        if disk_status.get("raid_supported") is not True:
            raise HTTPException(status_code=503, detail="Host RAID dependency is not ready")

    index_file = FRONTEND_DIR / "index.html"
    if not index_file.is_file():
        raise HTTPException(status_code=404, detail="Frontend is not installed")
    return FileResponse(index_file)
