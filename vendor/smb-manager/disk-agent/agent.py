#!/usr/bin/env python3
"""Narrow host-side disk inventory and explicitly-confirmed disk preparation agent."""
import fcntl
import json
import os
import re
import socketserver
import stat
import subprocess
import tempfile
import uuid as uuidlib
from http.server import BaseHTTPRequestHandler
from pathlib import Path

SOCKET_DIR = "/run/smb-disk-agent"
SOCKET_PATH = os.path.join(SOCKET_DIR, "agent.sock")
LSBLK = "/usr/bin/lsblk"
BLKID = "/usr/sbin/blkid"
SGDISK = "/usr/sbin/sgdisk"
MKFS_EXT4 = "/usr/sbin/mkfs.ext4"
PARTPROBE = "/usr/sbin/partprobe"
SYSTEMD_ESCAPE = "/usr/bin/systemd-escape"
SYSTEMCTL = "/usr/bin/systemctl"
SYSTEMD_RUN = "/usr/bin/systemd-run"
APT_GET = "/usr/bin/apt-get"
UDEVADM = "/usr/bin/udevadm"
FINDMNT = "/usr/bin/findmnt"
MDADM = "/usr/sbin/mdadm"
WIPEFS = "/usr/sbin/wipefs"
MODPROBE = "/usr/sbin/modprobe"
MDADM_CONF = Path("/etc/mdadm/mdadm.conf")
OS_RELEASE = Path("/etc/os-release")
APT_SOURCES_LIST = Path("/etc/apt/sources.list")
APT_SOURCES_DIR = Path("/etc/apt/sources.list.d")
RAID_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,23}$")
COLUMNS = "NAME,KNAME,PATH,TYPE,MAJ:MIN,SIZE,RO,RM,TRAN,MODEL,SERIAL,FSTYPE,FSVER,LABEL,UUID,MOUNTPOINTS,PKNAME"
MOUNT_ROOT = Path("/mnt/smb-manager")
OPERATION_LOCK = Path("/run/smb-disk-agent/operation.lock")
FSTAB = Path("/etc/fstab")
DEVICE_RE = re.compile(r"^/dev/[a-zA-Z0-9._/-]+$")
UUID_RE = re.compile(r"^[A-Fa-f0-9-]{8,64}$")
MAX_BODY = 4096


class AgentError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def command(args, timeout=30):
    try:
        result = subprocess.run(
            args, check=True, capture_output=True, text=True, timeout=timeout
        )
        return result.stdout.strip()
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "command failed").strip()
        raise AgentError(500, detail[-1200:]) from exc
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AgentError(500, str(exc)) from exc


def raw_inventory():
    result = subprocess.run(
        [LSBLK, "--json", "--bytes", "--paths", "--output", COLUMNS],
        check=True, capture_output=True, text=True, timeout=10,
    )
    return json.loads(result.stdout).get("blockdevices", [])


def clean_device(device):
    if device.get("type") in {"loop", "rom", "ram"}:
        return None
    item = {key.lower(): value for key, value in device.items() if key != "children"}
    mountpoints = item.get("mountpoints")
    if mountpoints is not None:
        item["mountpoints"] = list(dict.fromkeys(mountpoints))
    children = [child for raw in device.get("children", []) if (child := clean_device(raw)) is not None]
    if children:
        item["children"] = children
    return item


def parse_mdadm_export_members(values, member_count):
    """Parse mdadm export keys, which identify devices by kernel name, not index."""
    by_role = {}
    prefix = "MD_DEVICE_"
    suffix = "_DEV"

    for key, member_path in values.items():
        if not key.startswith(prefix) or not key.endswith(suffix):
            continue

        token = key[len(prefix):-len(suffix)]
        role = values.get(f"{prefix}{token}_ROLE", "")
        if not role.isdigit():
            continue

        if member_path and (
            not DEVICE_RE.fullmatch(member_path)
            or ".." in Path(member_path).parts
        ):
            member_path = ""

        state = values.get(f"{prefix}{token}_STATE", "")
        if not state:
            state = "active sync" if member_path else "missing"

        by_role[int(role)] = {
            "device": member_path,
            "role": role,
            "state": state,
        }

    return [
        by_role.get(index, {
            "device": "",
            "role": str(index),
            "state": "missing",
        })
        for index in range(member_count)
    ]


def raid_inventory():
    if not os.path.isfile(MDADM) or not os.access(MDADM, os.X_OK):
        return []
    scan = subprocess.run(
        [MDADM, "--detail", "--scan"],
        capture_output=True, text=True, timeout=15, check=False,
    )
    if scan.returncode != 0:
        raise AgentError(503, "Unable to inspect software RAID arrays")
    arrays = []
    for line in scan.stdout.splitlines():
        fields = line.split()
        if len(fields) < 2 or fields[0] != "ARRAY":
            continue
        # mdadm may report /dev/md/<hostname>:<name>; use its real block node.
        device = canonical(fields[1])
        if not DEVICE_RE.fullmatch(device):
            continue
        detail = command([MDADM, "--detail", "--export", device], timeout=15)
        values = dict(entry.split("=", 1) for entry in detail.splitlines() if "=" in entry)
        try:
            uuid = command([BLKID, "-s", "UUID", "-o", "value", device], timeout=10)
        except AgentError:
            uuid = ""
        target = MOUNT_ROOT / uuid if uuid and UUID_RE.fullmatch(uuid) else None
        member_count = int(values.get("MD_DEVICES", "0") or 0)
        members = parse_mdadm_export_members(values, member_count)
        sysfs_md = Path("/sys/block") / Path(canonical(device)).name / "md"
        try:
            degraded = int((sysfs_md / "degraded").read_text(encoding="ascii").strip())
        except (OSError, ValueError):
            degraded = None
        arrays.append({
            "device": device,
            "name": values.get("MD_NAME", "").split(":", 1)[-1],
            "level": values.get("MD_LEVEL", ""),
            "array_uuid": values.get("MD_UUID", ""),
            "uuid": uuid,
            "state": values.get("MD_STATE", "unknown"),
            "raid_devices": member_count,
            "degraded": degraded,
            "members": members,
            "mounted": bool(target and os.path.ismount(target)),
            "mountpoints": [str(target)] if target and os.path.ismount(target) else [],
        })
    return arrays


def inventory():
    raw = raw_inventory()
    devices = [item for entry in raw if (item := clean_device(entry)) is not None]
    return {
        "schema_version": 1,
        "read_only": True,
        "devices": devices,
        "raid_supported": os.path.isfile(MDADM) and os.access(MDADM, os.X_OK),
        "raid_arrays": raid_inventory(),
    }


def flatten(devices):
    for device in devices:
        yield device
        yield from flatten(device.get("children", []))


def canonical(path):
    return os.path.realpath(path) if path else ""


def mounted(device):
    return any(
        mountpoint
        for item in flatten([device])
        for mountpoint in (item.get("mountpoints") or [])
        if mountpoint
    )


def root_disk_paths(raw_devices):
    try:
        root_source = command([FINDMNT, "-n", "-o", "SOURCE", "/"], timeout=5)
    except AgentError:
        raise AgentError(503, "Unable to determine the system root device")
    root_source = root_source.split("[", 1)[0]
    try:
        ancestors = command(
            [LSBLK, "--inverse", "--noheadings", "--paths", "--output", "PATH", root_source],
            timeout=10,
        )
    except AgentError as exc:
        raise AgentError(503, "Unable to trace the system disk; refusing destructive operation") from exc
    protected = {canonical(line.strip()) for line in ancestors.splitlines() if line.strip()}
    protected.add(canonical(root_source))
    return protected


def active_swap_paths():
    try:
        lines = Path("/proc/swaps").read_text().splitlines()[1:]
    except OSError as exc:
        raise AgentError(503, "Unable to inspect active swap devices") from exc
    return {canonical(line.split()[0]) for line in lines if line.split()}


def validate_target(data):
    device_path = data.get("device")
    if not isinstance(device_path, str) or not DEVICE_RE.fullmatch(device_path):
        raise AgentError(400, "Invalid block device path")
    if canonical(device_path) != device_path or not os.path.exists(device_path):
        raise AgentError(400, "Device path must be an existing canonical /dev path")
    if not stat.S_ISBLK(os.stat(device_path).st_mode):
        raise AgentError(400, "Selected path is not a block device")

    raw = raw_inventory()
    matches = [item for item in flatten(raw) if item.get("path") == device_path]
    if len(matches) != 1:
        raise AgentError(404, "Block device was not found in the current inventory")
    device = matches[0]
    if device.get("type") != "disk":
        raise AgentError(400, "Only whole physical disks can be prepared")
    if bool(device.get("ro")):
        raise AgentError(409, "Disk is read-only")
    if bool(device.get("rm")):
        raise AgentError(409, "Removable disks are not supported")
    if mounted(device):
        raise AgentError(409, "Disk or one of its partitions is mounted")
    nodes = list(flatten([device]))
    swap_paths = active_swap_paths()
    if any(canonical(item.get("path")) in swap_paths for item in nodes):
        raise AgentError(409, "Disk or one of its partitions is active swap")
    if canonical(device_path) in root_disk_paths(raw):
        raise AgentError(409, "Refusing to modify the system disk")
    for node in nodes:
        holders = Path("/sys/class/block") / Path(str(node.get("kname"))).name / "holders"
        if not holders.is_dir() or any(holders.iterdir()):
            raise AgentError(409, "Disk or one of its partitions has active device holders")
    expected_serial = data.get("expected_serial")
    expected_size = data.get("expected_size")
    expected_maj_min = data.get("expected_maj_min")
    if not isinstance(expected_serial, str) or not expected_serial.strip():
        raise AgentError(409, "Disk has no stable serial number; refusing destructive operation")
    if (expected_size != device.get("size") or expected_serial != device.get("serial")
            or expected_maj_min != device.get("maj:min")):
        raise AgentError(409, "Disk identity changed; refresh the inventory and confirm again")
    return device


def prepare_disk(data):
    device = validate_target(data)
    path = device["path"]
    if not MOUNT_ROOT.is_dir() or not os.access(MOUNT_ROOT, os.W_OK):
        raise AgentError(503, "Dedicated mount root is not writable")
    if not FSTAB.is_file() or not os.access(FSTAB, os.W_OK):
        raise AgentError(503, "System fstab is not writable")
    required_tools = (SGDISK, MKFS_EXT4, PARTPROBE, UDEVADM, BLKID, SYSTEMD_ESCAPE, SYSTEMCTL)
    if any(not os.path.isfile(tool) or not os.access(tool, os.X_OK) for tool in required_tools):
        raise AgentError(503, "Required disk-management tools are missing; install gdisk, parted, e2fsprogs and util-linux")
    if data.get("confirm") != f"FORMAT {path}":
        raise AgentError(400, f"Confirmation must exactly match: FORMAT {path}")

    # The target is selected from the fresh lsblk inventory and all arguments are fixed.
    command([SGDISK, "--zap-all", path], timeout=30)
    command([SGDISK, "--new=1:0:0", "--typecode=1:8300", "--change-name=1:SMB-DATA", path], timeout=30)
    command([PARTPROBE, path], timeout=10)
    command([UDEVADM, "settle", "--timeout=15"], timeout=20)

    refreshed = raw_inventory()
    parent = next((item for item in refreshed if item.get("path") == path), None)
    partitions = [
        item for item in (parent or {}).get("children", [])
        if item.get("type") == "part"
    ]
    if len(partitions) != 1 or not partitions[0].get("path"):
        raise AgentError(500, "Expected exactly one new partition; refusing to continue")
    partition = partitions[0]["path"]
    command([MKFS_EXT4, "-F", "-L", "SMB-DATA", partition], timeout=180)
    uuid = command([BLKID, "-s", "UUID", "-o", "value", partition], timeout=10)
    if not UUID_RE.fullmatch(uuid):
        raise AgentError(500, "Unable to verify the new ext4 filesystem UUID")

    target = MOUNT_ROOT / uuid
    if target.exists() and any(target.iterdir()):
        raise AgentError(409, "The target mount directory already exists and is not empty")
    target.mkdir(parents=True, exist_ok=True)

    entry = f"UUID={uuid} {target} ext4 noauto,nofail,x-systemd.device-timeout=10 0 2"
    try:
        with FSTAB.open("a+", encoding="utf-8") as fstab:
            fcntl.flock(fstab.fileno(), fcntl.LOCK_EX)
            fstab.seek(0)
            existing = fstab.read()
            if f"UUID={uuid}" in existing or str(target) in existing:
                raise AgentError(409, "An fstab entry for this disk already exists")
            fstab.seek(0, os.SEEK_END)
            if existing and not existing.endswith("\n"):
                fstab.write("\n")
            fstab.write(entry + "\n")
            fstab.flush()
            os.fsync(fstab.fileno())
        unit_name = command([SYSTEMD_ESCAPE, "--path", "--suffix=mount", str(target)], timeout=10)
        command([SYSTEMCTL, "daemon-reload"], timeout=30)
        command([SYSTEMCTL, "start", unit_name], timeout=60)
    except Exception:
        # Keep the filesystem intact, but do not leave a stale fstab entry on a failed mount.
        try:
            content = FSTAB.read_text(encoding="utf-8")
            FSTAB.write_text("\n".join(line for line in content.splitlines() if line != entry) + "\n", encoding="utf-8")
        except OSError:
            pass
        raise

    return {
        "ok": True,
        "device": path,
        "serial": device.get("serial"),
        "size": device.get("size"),
        "partition": partition,
        "filesystem": "ext4",
        "uuid": uuid,
        "mountpoint": str(target),
        "message": "Disk prepared and mounted",
    }


 
def validate_raid_spec(data):
    level = data.get("level")
    name = data.get("name")
    selected = data.get("disks")
    if level not in {"raid0", "raid1"}:
        raise AgentError(400, "Only RAID 0 and RAID 1 are supported")
    if not isinstance(name, str) or not RAID_NAME_RE.fullmatch(name):
        raise AgentError(400, "RAID name must contain 1-24 letters, digits, underscores or hyphens")
    if not isinstance(selected, list) or not 2 <= len(selected) <= 8:
        raise AgentError(400, "Select between 2 and 8 physical disks")
    paths = [item.get("device") for item in selected if isinstance(item, dict)]
    if len(paths) != len(selected) or len(set(paths)) != len(paths):
        raise AgentError(400, "RAID disk selection is invalid or contains duplicates")
    if (Path("/dev/md") / name).exists():
        raise AgentError(409, "An array with this name already exists")
    validated = []
    serials = set()
    for item in selected:
        device = validate_target(item)
        serial = device.get("serial")
        if serial in serials:
            raise AgentError(409, "Selected disks do not have unique serial numbers")
        serials.add(serial)
        validated.append(device)
    return level, name, validated


def resolve_raid_device(array_name, sys_block=Path("/sys/block"), dev_root=Path("/dev")):
    """Resolve an mdadm array name to its actual kernel block device via MD UUID."""
    scan = command([MDADM, "--detail", "--scan"], timeout=15)
    candidates = []

    for line in scan.splitlines():
        fields = line.split()
        if len(fields) < 2 or fields[0] != "ARRAY":
            continue

        metadata = {}
        for field in fields[2:]:
            if "=" in field:
                key, value = field.split("=", 1)
                metadata[key] = value

        # Fall back to the ARRAY path when mdadm omits name=.
        path_name = fields[1].rsplit("/", 1)[-1]
        md_name = metadata.get("name", path_name).rsplit(":", 1)[-1]
        md_uuid = re.sub(r"[:-]", "", metadata.get("UUID", "")).lower()
        if md_name == array_name and md_uuid:
            candidates.append(md_uuid)

    candidates = list(dict.fromkeys(candidates))
    if len(candidates) != 1:
        raise AgentError(500, "Unable to identify the new RAID array by MD UUID")

    expected_uuid = candidates[0]
    matches = []

    for uuid_file in sys_block.glob("md*/md/uuid"):
        try:
            actual_uuid = re.sub(r"[:-]", "", uuid_file.read_text(encoding="ascii").strip()).lower()
        except OSError:
            continue

        if actual_uuid != expected_uuid:
            continue

        device = dev_root / uuid_file.parents[1].name
        device = Path(canonical(str(device)))

        if (
            device.parent == dev_root
            and device.name.startswith("md")
            and device.name[2:].isdigit()
            and device.exists()
            and stat.S_ISBLK(device.stat().st_mode)
        ):
            matches.append(str(device))

    matches = list(dict.fromkeys(matches))
    if len(matches) != 1:
        raise AgentError(500, "Unable to resolve the new RAID UUID to one block device")

    return matches[0]



def _write_mdadm_array_config(array_path):
    scan = command([MDADM, "--detail", "--scan"], timeout=15)
    array_name = Path(array_path).name

    def matches_name(line):
        fields = line.split()
        if len(fields) < 2 or fields[0] != "ARRAY":
            return False
        metadata = dict(
            field.split("=", 1) for field in fields[2:] if "=" in field
        )
        scanned_name = metadata.get("name", fields[1].rsplit("/", 1)[-1])
        return scanned_name.rsplit(":", 1)[-1] == array_name

    entries = [
        line.strip() for line in scan.splitlines()
        if matches_name(line) and "UUID=" in line
    ]
    if len(entries) != 1:
        raise AgentError(500, "Unable to identify the new RAID array in mdadm scan output")

    entry_fields = entries[0].split()
    entry_uuid = next(
        field.split("=", 1)[1] for field in entry_fields[2:]
        if field.startswith("UUID=")
    )
    MDADM_CONF.parent.mkdir(parents=True, exist_ok=True)
    if MDADM_CONF.is_symlink():
        raise AgentError(503, "mdadm configuration must not be a symbolic link")
    existing = MDADM_CONF.read_text(encoding="utf-8") if MDADM_CONF.exists() else ""
    if any(
        len(fields := line.split()) >= 2 and fields[0] == "ARRAY"
        and (
            any(field == f"UUID={entry_uuid}" for field in fields[2:])
            or matches_name(line)
        )
        for line in existing.splitlines()
    ):
        raise AgentError(409, "RAID array is already registered in mdadm.conf")

    updated = existing
    if updated and not updated.endswith("\n"):
        updated += "\n"
    updated += entries[0] + "\n"
    fd, temporary_name = tempfile.mkstemp(prefix=".mdadm.conf.", dir=str(MDADM_CONF.parent))
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(updated)
            output.flush()
            os.fsync(output.fileno())
        os.chmod(temporary, stat.S_IMODE(MDADM_CONF.stat().st_mode) if MDADM_CONF.exists() else 0o644)
        os.replace(temporary, MDADM_CONF)
    finally:
        temporary.unlink(missing_ok=True)


def build_mdadm_create_args(level, name, paths):
    args = [
        MDADM, "--create", f"/dev/md/{name}", "--run", "--metadata=1.2",
        f"--level={level}", f"--raid-devices={len(paths)}",
        f"--name={name}", "--force",
    ]
    if level == "raid1":
        args.append("--bitmap=internal")
    return args


def cleanup_stale_md_device_nodes(dev_dir=Path("/dev"), sys_dev_block=Path("/sys/dev/block")):
    """Remove only orphaned numeric md block nodes with no live sysfs device."""
    if not sys_dev_block.is_dir():
        raise AgentError(503, "Unable to verify md device nodes against sysfs; refusing cleanup")
    removed = []
    for node in sorted(dev_dir.glob("md*")):
        if not re.fullmatch(r"md[0-9]+", node.name):
            continue
        try:
            info = node.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISBLK(info.st_mode):
            continue
        major = os.major(info.st_rdev)
        minor = os.minor(info.st_rdev)
        if major != 9:
            continue
        if (sys_dev_block / f"{major}:{minor}").exists():
            continue
        try:
            node.unlink()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise AgentError(
                503,
                f"Unable to remove stale md device node {node}: {exc}",
            ) from exc
        removed.append(str(node))
    return removed


def ensure_raid_kernel_support(level, modprobe=MODPROBE, mdstat_path=Path("/proc/mdstat")):
    """Verify an active RAID personality, loading it only when necessary."""
    personality = {"raid0": "raid0", "raid1": "raid1"}.get(level)
    if personality is None:
        raise AgentError(400, "Unsupported RAID level")

    def read_personalities():
        try:
            return mdstat_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise AgentError(
                503,
                f"Unable to verify kernel RAID support; disks were not modified: {exc}",
            ) from exc

    # A sandboxed service may be allowed to inspect /proc/mdstat but not load
    # kernel modules. Do not invoke modprobe when the requested personality is
    # already active.
    if f"[{personality}]" in read_personalities():
        return

    if not os.path.isfile(modprobe) or not os.access(modprobe, os.X_OK):
        raise AgentError(
            503,
            "Kernel RAID support unavailable: modprobe is missing; disks were not modified",
        )

    try:
        command([modprobe, personality], timeout=15)
    except AgentError as exc:
        raise AgentError(
            503,
            f"Kernel RAID support for {personality} is unavailable; disks were not modified: {exc}",
        ) from exc

    if f"[{personality}]" not in read_personalities():
        raise AgentError(
            503,
            f"Kernel RAID personality {personality} is not active; disks were not modified",
        )


def build_mdadm_online_replace_commands(array_path, old_member, new_member):
    """Add the new disk as a spare before asking mdadm to replace the active member."""
    return [
        build_mdadm_add_args(array_path, new_member),
        build_mdadm_replace_args(array_path, old_member, new_member),
    ]


def build_mdadm_add_args(array_path, new_member):
    """Build the mdadm command that adds a replacement to a degraded mirror."""
    return [MDADM, "--manage", array_path, "--add", new_member]


def build_mdadm_replace_args(array_path, old_member, new_member):
    """Build an online RAID1 member replacement without stopping the array."""
    return [
        MDADM, "--manage", array_path,
        "--replace", old_member, "--with", new_member,
    ]


def _raid_mount_identity(data):
    array_path = data.get("device")
    expected_uuid = data.get("expected_uuid")
    if not isinstance(array_path, str) or not DEVICE_RE.fullmatch(array_path):
        raise AgentError(400, "Invalid RAID device path")
    if not os.path.exists(array_path) or not stat.S_ISBLK(os.stat(array_path).st_mode):
        raise AgentError(404, "RAID block device was not found")
    if not isinstance(expected_uuid, str) or not UUID_RE.fullmatch(expected_uuid):
        raise AgentError(400, "Invalid RAID filesystem UUID")
    actual_uuid = command([BLKID, "-s", "UUID", "-o", "value", array_path], timeout=10)
    actual_type = command([BLKID, "-s", "TYPE", "-o", "value", array_path], timeout=10)
    if actual_uuid != expected_uuid or actual_type != "ext4":
        raise AgentError(409, "RAID filesystem identity changed; refresh inventory")
    detail = command([MDADM, "--detail", "--export", array_path], timeout=15)
    values = dict(line.split("=", 1) for line in detail.splitlines() if "=" in line)
    if not values.get("MD_UUID") or values.get("MD_LEVEL") not in {"raid0", "raid1"}:
        raise AgentError(409, "Selected device is not a supported active RAID array")
    target = MOUNT_ROOT / expected_uuid
    if target.parent != MOUNT_ROOT or target.name != expected_uuid or target.is_symlink():
        raise AgentError(409, "Managed RAID mountpoint is invalid")
    return array_path, expected_uuid, target, values


def _replace_fstab_lines(lines, entry, remove):
    matches = [
        line for line in lines
        if line.strip() and not line.lstrip().startswith("#")
        and (line.split()[0] == entry.split()[0]
             or (len(line.split()) > 1 and line.split()[1] == entry.split()[1]))
    ]
    if remove:
        if matches != [entry]:
            raise AgentError(409, "Expected exactly one managed RAID fstab entry; refusing operation")
        return [line for line in lines if line != entry]
    if matches and matches != [entry]:
        raise AgentError(409, "Conflicting fstab entry exists for this RAID filesystem")
    return lines if matches else lines + [entry]


def _write_fstab_lines(lines):
    fd, temp_name = tempfile.mkstemp(prefix=".fstab.raid.", dir=str(FSTAB.parent))
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write("\\n".join(lines).rstrip("\\n") + "\\n")
            output.flush()
            os.fsync(output.fileno())
        os.chmod(temp, stat.S_IMODE(FSTAB.stat().st_mode))
        os.replace(temp, FSTAB)
    finally:
        temp.unlink(missing_ok=True)


def manage_raid_mount(data, mount):
    array_path, expected_uuid, target, values = _raid_mount_identity(data)
    if not MOUNT_ROOT.is_dir() or not os.access(MOUNT_ROOT, os.W_OK):
        raise AgentError(503, "Dedicated mount root is not writable")
    if not FSTAB.is_file() or not os.access(FSTAB, os.W_OK):
        raise AgentError(503, "System fstab is not writable")
    entry = f"UUID={expected_uuid} {target} ext4 noauto,nofail,x-systemd.device-timeout=30 0 2"
    try:
        lines = FSTAB.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise AgentError(503, "Unable to read fstab") from exc
    unit_name = command([SYSTEMD_ESCAPE, "--path", "--suffix=mount", str(target)], timeout=10)

    if mount:
        if os.path.ismount(target):
            return {"ok": True, "device": canonical(array_path), "uuid": expected_uuid,
                    "raid_level": values.get("MD_LEVEL"), "name": f"RAID {values.get('MD_LEVEL', 'raid1')[-1]} — {values.get('MD_NAME', 'data').split(':', 1)[-1]}",
                    "mountpoint": str(target), "mounted": True, "message": "RAID filesystem is already mounted"}
        if target.exists() and (target.is_symlink() or any(target.iterdir())):
            raise AgentError(409, "RAID mountpoint exists and is not an empty managed directory")
        target.mkdir(parents=True, exist_ok=True)
        updated = _replace_fstab_lines(lines, entry, False)
        try:
            if updated != lines:
                _write_fstab_lines(updated)
            command([SYSTEMCTL, "daemon-reload"], timeout=30)
            command([SYSTEMCTL, "start", unit_name], timeout=120)
            if not os.path.ismount(target):
                raise AgentError(503, "RAID mount unit started but filesystem is not mounted")
            source = command([FINDMNT, "-n", "-o", "SOURCE", "--mountpoint", str(target)], timeout=10)
            if canonical(source.split("[", 1)[0]) != canonical(array_path):
                raise AgentError(409, "Mounted filesystem source does not match the selected RAID array")
        except Exception:
            if updated != lines:
                try:
                    _write_fstab_lines(lines)
                    command([SYSTEMCTL, "daemon-reload"], timeout=30)
                except Exception:
                    pass
            raise
        return {"ok": True, "device": canonical(array_path), "uuid": expected_uuid,
                "raid_level": values.get("MD_LEVEL"), "name": f"RAID {values.get('MD_LEVEL', 'raid1')[-1]} — {values.get('MD_NAME', 'data').split(':', 1)[-1]}",
                "mountpoint": str(target), "mounted": True, "message": "RAID filesystem mounted"}

    if not os.path.ismount(target):
        raise AgentError(409, "RAID filesystem is not mounted")
    source = command([FINDMNT, "-n", "-o", "SOURCE", "--mountpoint", str(target)], timeout=10)
    if canonical(source.split("[", 1)[0]) != canonical(array_path):
        raise AgentError(409, "Mountpoint is backed by a different block device")
    nested = subprocess.run(
        [FINDMNT, "--raw", "--noheadings", "--output", "TARGET", "--submounts", str(target)],
        capture_output=True, text=True, timeout=10,
    )
    nested_targets = {line.strip() for line in nested.stdout.splitlines() if line.strip()}
    if nested.returncode != 0 or nested_targets != {str(target)}:
        raise AgentError(409, "Nested mounts exist below the RAID mountpoint")
    updated = _replace_fstab_lines(lines, entry, True)
    command([SYSTEMCTL, "stop", unit_name], timeout=120)
    if os.path.ismount(target):
        raise AgentError(409, "RAID filesystem is busy; it remains mounted and registered")
    _write_fstab_lines(updated)
    command([SYSTEMCTL, "daemon-reload"], timeout=30)
    try:
        target.rmdir()
    except OSError:
        pass
    return {"ok": True, "device": canonical(array_path), "uuid": expected_uuid,
            "mountpoint": str(target), "mounted": False, "message": "RAID filesystem unmounted; array and data preserved"}


def replace_raid1_member(data):
    try:
        ensure_mdadm_available()
    except RuntimeError as exc:
        raise AgentError(503, f"RAID dependency unavailable: {exc}") from exc
    array_path = data.get("array")
    expected_array_uuid = data.get("expected_array_uuid")
    old_member = data.get("old_member")
    new_disk_data = data.get("new_disk")
    if not isinstance(array_path, str) or not DEVICE_RE.fullmatch(array_path) or not os.path.exists(array_path):
        raise AgentError(404, "RAID array device was not found")
    detail = command([MDADM, "--detail", "--export", array_path], timeout=15)
    values = dict(line.split("=", 1) for line in detail.splitlines() if "=" in line)
    if values.get("MD_UUID") != expected_array_uuid:
        raise AgentError(409, "RAID array identity changed; refresh inventory")
    if values.get("MD_LEVEL") != "raid1" or int(values.get("MD_DEVICES", "0") or 0) != 2:
        raise AgentError(409, "Online replacement is supported only for two-disk RAID1 mirrors")
    if old_member is not None and (not isinstance(old_member, str) or not DEVICE_RE.fullmatch(old_member)):
        raise AgentError(400, "Invalid RAID member path")
    members = parse_mdadm_export_members(values, 2)
    old_matches = [
        item for item in members
        if old_member and item["device"]
        and canonical(item["device"]) == canonical(old_member)
    ]
    md_name = Path(canonical(array_path)).name
    sysfs_md = Path("/sys/block") / md_name / "md"
    try:
        degraded = int((sysfs_md / "degraded").read_text(encoding="ascii").strip())
    except (OSError, ValueError) as exc:
        raise AgentError(503, "Unable to verify degraded RAID state; refusing replacement") from exc
    if old_member:
        if len(old_matches) != 1:
            raise AgentError(409, "Selected member is no longer part of this RAID1 array")
        old_state = old_matches[0]["state"].lower()
        if not old_state:
            raise AgentError(409, "Selected member state is unknown; refusing replacement")
        if degraded > 0 and not any(flag in old_state for flag in ("faulty", "removed")):
            raise AgentError(409, "RAID1 is degraded; add a disk to the missing slot instead of replacing the surviving member")
    elif degraded < 1:
        raise AgentError(409, "The RAID1 mirror is not degraded; select an existing member to replace")
    if not isinstance(new_disk_data, dict):
        raise AgentError(400, "Replacement disk identity is required")
    new_disk = validate_target(new_disk_data)
    new_path = new_disk["path"]
    if any(
        item["device"] and canonical(item["device"]) == canonical(new_path)
        for item in members
    ):
        raise AgentError(409, "Replacement disk is already a member of this array")
    if new_disk.get("children") or new_disk.get("fstype") or new_disk.get("uuid") or new_disk.get("label") or new_disk.get("pttype"):
        raise AgentError(409, "Replacement disk must be blank and have no partitions or filesystem signatures")
    component_size_path = sysfs_md / "component_size"
    try:
        required_bytes = int(component_size_path.read_text(encoding="ascii").strip()) * 512
    except (OSError, ValueError) as exc:
        raise AgentError(503, "Unable to verify RAID component size; refusing replacement") from exc
    if int(new_disk.get("size") or 0) < required_bytes:
        raise AgentError(409, "Replacement disk is smaller than the RAID member size")
    if old_member:
        phrase = f"REPLACE {old_member} WITH {new_path}"
        if data.get("confirm") != phrase:
            raise AgentError(400, f"Confirmation must exactly match: {phrase}")
        if "faulty" in old_state or "removed" in old_state:
            command([MDADM, "--manage", array_path, "--remove", old_member], timeout=60)
            command(build_mdadm_add_args(array_path, new_path), timeout=120)
        else:
            add_args, replace_args = build_mdadm_online_replace_commands(array_path, old_member, new_path)
            command(add_args, timeout=120)
            command(replace_args, timeout=300)
    else:
        phrase = f"ADD {new_path} TO {array_path}"
        if data.get("confirm") != phrase:
            raise AgentError(400, f"Confirmation must exactly match: {phrase}")
        command([MDADM, "--manage", array_path, "--add", new_path], timeout=120)
    command([UDEVADM, "settle", "--timeout=30"], timeout=35)
    return {
        "ok": True, "array": array_path, "old_member": old_member or None,
        "new_member": new_path, "serial": new_disk.get("serial"),
        "status": "rebuilding",
        "message": "Replacement accepted; RAID1 resynchronization is in progress",
    }


def create_raid_array(data):
    try:
        ensure_mdadm_available()
    except RuntimeError as exc:
        raise AgentError(503, f"RAID dependency unavailable: {exc}") from exc
    level, name, devices = validate_raid_spec(data)
    if not MOUNT_ROOT.is_dir() or not os.access(MOUNT_ROOT, os.W_OK):
        raise AgentError(503, "Dedicated mount root is not writable")
    if not FSTAB.is_file() or not os.access(FSTAB, os.W_OK):
        raise AgentError(503, "System fstab is not writable")
    required_tools = (MDADM, UDEVADM, MKFS_EXT4, BLKID, SYSTEMD_ESCAPE, SYSTEMCTL)
    if any(not os.path.isfile(tool) or not os.access(tool, os.X_OK) for tool in required_tools):
        raise AgentError(503, "RAID tools are unavailable; install mdadm and standard disk utilities")
    phrase = f"CREATE RAID{level[-1]} {name}"
    if data.get("confirm") != phrase:
        raise AgentError(400, f"Confirmation must exactly match: {phrase}")

    # This must happen before wipefs/sgdisk: loading or validating the kernel
    # RAID personality is a non-destructive preflight.
    ensure_raid_kernel_support(level)

    array_path = f"/dev/md/{name}"
    if os.path.exists(array_path):
        raise AgentError(409, "The requested RAID device path already exists")
    if MDADM_CONF.is_symlink():
        raise AgentError(503, "mdadm configuration must not be a symbolic link")
    if MDADM_CONF.exists():
        for line in MDADM_CONF.read_text(encoding="utf-8").splitlines():
            fields = line.split()
            if len(fields) >= 2 and fields[0] == "ARRAY" and fields[1] == array_path:
                raise AgentError(409, "An array with this name is already registered in mdadm.conf")
    paths = [device["path"] for device in devices]
    # mdadm may reuse a numeric /dev/mdN node left behind by a failed
    # create. If no matching sysfs device exists, the node is orphaned and
    # prevents mdadm from opening the newly allocated array device.
    cleanup_stale_md_device_nodes()

    # Let mdadm allocate its metadata before any separate disk-cleanup command.
    # In particular, do not wipe partition/filesystem signatures before mdadm
    # has accepted the selected members and successfully started the array.
    mdadm_args = build_mdadm_create_args(level, name, paths)
    command([*mdadm_args, *paths], timeout=300)
    command([UDEVADM, "settle", "--timeout=30"], timeout=35)
    resolved_array_path = resolve_raid_device(name)
    _write_mdadm_array_config(array_path)

    command([MKFS_EXT4, "-F", "-L", f"SMB-RAID-{name}", resolved_array_path], timeout=300)
    uuid = command([BLKID, "-s", "UUID", "-o", "value", resolved_array_path], timeout=10)
    if not UUID_RE.fullmatch(uuid):
        raise AgentError(500, "Unable to verify the new RAID filesystem UUID")
    target = MOUNT_ROOT / uuid
    if target.exists() or target.is_symlink():
        raise AgentError(409, "RAID mount directory already exists")
    target.mkdir(parents=True, exist_ok=False)
    entry = f"UUID={uuid} {target} ext4 noauto,nofail,x-systemd.device-timeout=30 0 2"
    try:
        with FSTAB.open("a+", encoding="utf-8") as fstab:
            fcntl.flock(fstab.fileno(), fcntl.LOCK_EX)
            fstab.seek(0)
            existing = fstab.read()
            if f"UUID={uuid}" in existing or str(target) in existing:
                raise AgentError(409, "An fstab entry for this RAID filesystem already exists")
            fstab.seek(0, os.SEEK_END)
            if existing and not existing.endswith("\n"):
                fstab.write("\n")
            fstab.write(entry + "\n")
            fstab.flush()
            os.fsync(fstab.fileno())
        unit_name = command([SYSTEMD_ESCAPE, "--path", "--suffix=mount", str(target)], timeout=10)
        command([SYSTEMCTL, "daemon-reload"], timeout=30)
        command([SYSTEMCTL, "start", unit_name], timeout=120)
    except Exception:
        try:
            current = FSTAB.read_text(encoding="utf-8")
            FSTAB.write_text("\n".join(line for line in current.splitlines() if line != entry) + "\n", encoding="utf-8")
            command([SYSTEMCTL, "daemon-reload"], timeout=30)
        except Exception:
            pass
        try:
            target.rmdir()
        except OSError:
            pass
        raise

    return {
        "ok": True,
        "device": resolved_array_path,
        "serial": None,
        "size": (min if level == "raid1" else sum)(int(item.get("size") or 0) for item in devices),
        "raid_level": level,
        "name": f"RAID {level[-1]} — {name}",
        "members": paths,
        "filesystem": "ext4",
        "uuid": uuid,
        "mountpoint": str(target),
        "message": f"RAID {level[-1]} array created and mounted",
    }

def mount_existing_disk(data):
    partition_path = data.get("partition")
    expected_uuid = data.get("expected_uuid")
    if not isinstance(partition_path, str) or not DEVICE_RE.fullmatch(partition_path):
        raise AgentError(400, "Invalid partition path")
    if canonical(partition_path) != partition_path or not os.path.exists(partition_path):
        raise AgentError(404, "Partition does not exist")
    if not stat.S_ISBLK(os.stat(partition_path).st_mode):
        raise AgentError(400, "Selected path is not a block device")
    if not isinstance(expected_uuid, str) or not UUID_RE.fullmatch(expected_uuid):
        raise AgentError(400, "Invalid expected filesystem UUID")

    raw = raw_inventory()
    nodes = list(flatten(raw))
    matches = [item for item in nodes if item.get("path") == partition_path]
    if len(matches) != 1 or matches[0].get("type") != "part":
        raise AgentError(404, "Partition was not found in the current inventory")
    partition = matches[0]
    parent_path = partition.get("pkname")
    parents = [item for item in raw if item.get("kname") == parent_path or item.get("path") == parent_path]
    if len(parents) != 1 or parents[0].get("type") != "disk":
        raise AgentError(409, "Unable to identify the parent physical disk")
    disk = parents[0]
    if disk.get("ro") or disk.get("rm") or partition.get("ro"):
        raise AgentError(409, "Read-only or removable disks are not supported")
    if partition.get("fstype") != "ext4" or partition.get("uuid") != expected_uuid:
        raise AgentError(409, "Filesystem type or UUID changed; refresh the inventory")
    if mounted(disk):
        raise AgentError(409, "Disk or one of its partitions is already mounted")
    if canonical(disk.get("path")) in root_disk_paths(raw):
        raise AgentError(409, "Refusing to mount a partition on the system disk")
    swap_paths = active_swap_paths()
    if any(canonical(item.get("path")) in swap_paths for item in flatten([disk])):
        raise AgentError(409, "Disk or one of its partitions is active swap")
    for node in flatten([disk]):
        holders = Path("/sys/class/block") / Path(str(node.get("kname"))).name / "holders"
        if not holders.is_dir() or any(holders.iterdir()):
            raise AgentError(409, "Disk or one of its partitions has active device holders")

    target = MOUNT_ROOT / expected_uuid
    if not MOUNT_ROOT.is_dir() or not os.access(MOUNT_ROOT, os.W_OK):
        raise AgentError(503, "Dedicated mount root is not writable")
    if not FSTAB.is_file() or not os.access(FSTAB, os.W_OK):
        raise AgentError(503, "System fstab is not writable")
    if target.exists() and (target.is_symlink() or any(target.iterdir())):
        raise AgentError(409, "Target mount directory already exists and is not empty")
    if target.is_symlink():
        raise AgentError(409, "Target mount directory must not be a symbolic link")
    target.mkdir(parents=True, exist_ok=True)

    entry = f"UUID={expected_uuid} {target} ext4 noauto,nofail,x-systemd.device-timeout=10 0 2"
    try:
        with FSTAB.open("a+", encoding="utf-8") as fstab:
            fcntl.flock(fstab.fileno(), fcntl.LOCK_EX)
            fstab.seek(0)
            existing = fstab.read()
            if any(
                len(fields := line.split()) >= 2 and
                (fields[0] in {f"UUID={expected_uuid}", f"LABEL={partition.get('label')}"}
                 or fields[1] == str(target))
                for line in existing.splitlines()
            ):
                raise AgentError(409, "Filesystem UUID or mountpoint is already registered in fstab")
            fstab.seek(0, os.SEEK_END)
            if existing and not existing.endswith("\n"):
                fstab.write("\n")
            fstab.write(entry + "\n")
            fstab.flush()
            os.fsync(fstab.fileno())
        unit_name = command([SYSTEMD_ESCAPE, "--path", "--suffix=mount", str(target)], timeout=10)
        command([SYSTEMCTL, "daemon-reload"], timeout=30)
        command([SYSTEMCTL, "start", unit_name], timeout=60)
    except Exception:
        try:
            content = FSTAB.read_text(encoding="utf-8")
            FSTAB.write_text("\n".join(line for line in content.splitlines() if line != entry) + "\n", encoding="utf-8")
            command([SYSTEMCTL, "daemon-reload"], timeout=30)
        except Exception:
            pass
        try:
            target.rmdir()
        except OSError:
            pass
        raise

    return {
        "ok": True, "device": disk.get("path"), "partition": partition_path,
        "serial": disk.get("serial"), "size": disk.get("size"),
        "filesystem": "ext4", "uuid": expected_uuid,
        "mountpoint": str(target), "message": "Existing filesystem mounted without formatting",
    }


def unmount_existing_disk(data):
    expected_uuid = data.get("expected_uuid")
    device_path = data.get("device")
    if not isinstance(expected_uuid, str) or not UUID_RE.fullmatch(expected_uuid):
        raise AgentError(400, "Invalid filesystem UUID")
    if not isinstance(device_path, str) or not DEVICE_RE.fullmatch(device_path):
        raise AgentError(400, "Invalid disk path")
    if canonical(device_path) != device_path:
        raise AgentError(400, "Disk path must be canonical")
    target = MOUNT_ROOT / expected_uuid
    if target.parent != MOUNT_ROOT or target.name != expected_uuid:
        raise AgentError(400, "Invalid managed mountpoint")
    raw = raw_inventory()
    disks = [item for item in raw if item.get("path") == device_path and item.get("type") == "disk"]
    if len(disks) != 1:
        raise AgentError(404, "Physical disk was not found")
    disk = disks[0]
    partitions = [item for item in disk.get("children", []) if item.get("type") == "part" and item.get("uuid") == expected_uuid]
    if len(partitions) != 1 or partitions[0].get("fstype") != "ext4":
        raise AgentError(409, "Filesystem no longer matches the selected managed partition")
    if canonical(device_path) in root_disk_paths(raw):
        raise AgentError(409, "Refusing to unmount the system disk")
    entry = f"UUID={expected_uuid} {target} ext4 noauto,nofail,x-systemd.device-timeout=10 0 2"
    try:
        lines = FSTAB.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise AgentError(503, "Unable to read fstab") from exc
    matches = [line for line in lines if line.strip() and not line.lstrip().startswith("#")
               and (line.split()[0] == f"UUID={expected_uuid}" or (len(line.split()) > 1 and line.split()[1] == str(target)))]
    if matches != [entry]:
        raise AgentError(409, "Expected exactly one managed fstab entry; refusing to unmount")
    if not os.path.ismount(target):
        raise AgentError(409, "Managed filesystem is not mounted")
    sources = command([FINDMNT, "-n", "-o", "SOURCE", "--mountpoint", str(target)], timeout=10).splitlines()
    if not sources or any(canonical(source.strip().split("[", 1)[0]) != canonical(partitions[0].get("path")) for source in sources):
        raise AgentError(409, "Mountpoint is backed by a different block device")
    nested = subprocess.run(
        [FINDMNT, "--raw", "--noheadings", "--output", "TARGET", "--submounts", str(target)],
        capture_output=True, text=True, timeout=10,
    )
    nested_targets = {line.strip() for line in nested.stdout.splitlines() if line.strip()}
    if nested.returncode != 0 or nested_targets != {str(target)}:
        raise AgentError(409, "Nested mounts exist below the managed disk")
    unit_name = command([SYSTEMD_ESCAPE, "--path", "--suffix=mount", str(target)], timeout=10)
    command([SYSTEMCTL, "stop", unit_name], timeout=60)
    if os.path.ismount(target):
        raise AgentError(409, "Filesystem is busy; it remains registered and mounted")
    updated = "\\n".join(line for line in lines if line != entry) + "\\n"
    fd, temp_name = tempfile.mkstemp(prefix=".fstab.unmount.", dir=str(FSTAB.parent))
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(updated)
            output.flush()
            os.fsync(output.fileno())
        os.chmod(temp, stat.S_IMODE(FSTAB.stat().st_mode))
        os.replace(temp, FSTAB)
        command([SYSTEMCTL, "daemon-reload"], timeout=30)
        try:
            target.rmdir()
        except OSError:
            pass
    finally:
        temp.unlink(missing_ok=True)
    return {"ok": True, "device": device_path, "uuid": expected_uuid, "mountpoint": str(target), "message": "Filesystem unmounted; data preserved"}

def reformat_disk(data):
    """Safely reformat only an already-managed ext4 partition."""
    device_path = data.get("device")
    partition_path = data.get("partition")
    if not isinstance(device_path, str) or not DEVICE_RE.fullmatch(device_path):
        raise AgentError(400, "Invalid block device path")
    if not isinstance(partition_path, str) or not DEVICE_RE.fullmatch(partition_path):
        raise AgentError(400, "Invalid partition path")
    if canonical(device_path) != device_path or canonical(partition_path) != partition_path:
        raise AgentError(400, "Device paths must be canonical")
    if not os.path.exists(device_path) or not os.path.exists(partition_path):
        raise AgentError(404, "Disk or partition no longer exists")
    if not stat.S_ISBLK(os.stat(device_path).st_mode) or not stat.S_ISBLK(os.stat(partition_path).st_mode):
        raise AgentError(400, "Selected paths are not block devices")

    raw = raw_inventory()
    matches = [item for item in flatten(raw) if item.get("path") == device_path]
    if len(matches) != 1 or matches[0].get("type") != "disk":
        raise AgentError(404, "Whole disk was not found in the current inventory")
    device = matches[0]
    if bool(device.get("ro")) or bool(device.get("rm")):
        raise AgentError(409, "Read-only or removable disks are not supported")
    if canonical(device_path) in root_disk_paths(raw):
        raise AgentError(409, "Refusing to modify the system disk")

    nodes = list(flatten([device]))
    swap_paths = active_swap_paths()
    if any(canonical(item.get("path")) in swap_paths for item in nodes):
        raise AgentError(409, "Disk or one of its partitions is active swap")
    for node in nodes:
        holders = Path("/sys/class/block") / Path(str(node.get("kname"))).name / "holders"
        if not holders.is_dir() or any(holders.iterdir()):
            raise AgentError(409, "Disk or one of its partitions has active device holders")

    expected_serial = data.get("expected_serial")
    expected_size = data.get("expected_size")
    expected_maj_min = data.get("expected_maj_min")
    if (not isinstance(expected_serial, str) or not expected_serial.strip()
            or expected_size != device.get("size")
            or expected_serial != device.get("serial")
            or expected_maj_min != device.get("maj:min")):
        raise AgentError(409, "Disk identity changed; refresh the inventory and confirm again")

    all_partitions = [
        item for item in device.get("children", [])
        if item.get("type") == "part"
    ]
    partitions = [item for item in all_partitions if item.get("path") == partition_path]
    if len(all_partitions) != 1 or len(partitions) != 1:
        raise AgentError(409, "Reformat is limited to disks with exactly one managed partition")
    partition = partitions[0]
    old_uuid = str(data.get("expected_uuid", ""))
    if (partition.get("fstype") != "ext4" or not UUID_RE.fullmatch(old_uuid)
            or partition.get("uuid") != old_uuid):
        raise AgentError(409, "Partition is not the expected managed ext4 filesystem")

    old_target = MOUNT_ROOT / old_uuid
    mountpoints = {
        point for point in (partition.get("mountpoints") or []) if point
    }
    if mountpoints != {str(old_target)} or not os.path.ismount(old_target):
        raise AgentError(409, "Partition is not mounted at its expected managed mountpoint")

    mount_sources = [
        line.strip().split("[", 1)[0]
        for line in command(
            [FINDMNT, "-n", "-o", "SOURCE", "--mountpoint", str(old_target)],
            timeout=10,
        ).splitlines()
        if line.strip()
    ]
    if not mount_sources or any(
        canonical(source) != canonical(partition_path)
        for source in mount_sources
    ):
        raise AgentError(409, "Managed mountpoint is backed by a different block device")

    if any(
        point
        for node in nodes if node is not partition
        for point in (node.get("mountpoints") or [])
        if point
    ):
        raise AgentError(409, "Another partition on this disk is mounted")

    if not MOUNT_ROOT.is_dir() or not FSTAB.is_file() or not os.access(FSTAB, os.W_OK):
        raise AgentError(503, "Managed mount root or fstab is unavailable")
    old_entry = f"UUID={old_uuid} {old_target} ext4 noauto,nofail,x-systemd.device-timeout=10 0 2"
    try:
        fstab_content = FSTAB.read_text(encoding="utf-8")
    except OSError as exc:
        raise AgentError(503, "Unable to read fstab") from exc

    matching_fstab_entries = []
    for line in fstab_content.splitlines():
        fields = line.split()
        if len(fields) >= 2 and (
            fields[0] == f"UUID={old_uuid}" or fields[1] == str(old_target)
        ):
            matching_fstab_entries.append(line)
    if matching_fstab_entries != [old_entry]:
        raise AgentError(409, "Expected exactly one unambiguous managed fstab entry; refusing to reformat")

    nested = subprocess.run(
        [FINDMNT, "--raw", "--noheadings", "--output", "TARGET", "--submounts", str(old_target)],
        capture_output=True, text=True, timeout=10,
    )
    nested_targets = {
        line.strip() for line in nested.stdout.splitlines() if line.strip()
    }
    if nested.returncode != 0 or nested_targets != {str(old_target)}:
        raise AgentError(409, "Nested or unexpected mounts exist below the managed disk")

    if data.get("confirm") != f"REFORMAT {device_path}":
        raise AgentError(400, f"Confirmation must exactly match: REFORMAT {device_path}")

    required_tools = (MKFS_EXT4, BLKID, SYSTEMD_ESCAPE, SYSTEMCTL)
    if any(not os.path.isfile(tool) or not os.access(tool, os.X_OK) for tool in required_tools):
        raise AgentError(503, "Required filesystem-management tools are missing")

    # Pick the next UUID and stage the full replacement fstab before touching
    # the mounted filesystem. mkfs receives this UUID explicitly.
    new_uuid = str(uuidlib.uuid4())
    if not UUID_RE.fullmatch(new_uuid) or new_uuid in fstab_content:
        raise AgentError(500, "Unable to allocate a unique filesystem UUID")
    new_target = MOUNT_ROOT / new_uuid
    if new_target.exists() or new_target.is_symlink():
        raise AgentError(409, "New UUID mount directory already exists")
    new_target.mkdir(parents=True, exist_ok=False)

    new_entry = f"UUID={new_uuid} {new_target} ext4 noauto,nofail,x-systemd.device-timeout=10 0 2"
    updated_lines = [
        new_entry if line == old_entry else line
        for line in fstab_content.splitlines()
    ]
    updated_fstab = "\n".join(updated_lines) + "\n"

    temporary = None
    preserve_temporary = False
    try:
        try:
            fd, temporary_name = tempfile.mkstemp(
                prefix=".fstab.reformat.", dir=str(FSTAB.parent)
            )
            temporary = Path(temporary_name)
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                output.write(updated_fstab)
                output.flush()
                os.fsync(output.fileno())

            fstab_stat = FSTAB.stat()
            os.chmod(temporary, stat.S_IMODE(fstab_stat.st_mode))
            directory_fd = os.open(
                str(FSTAB.parent),
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0),
            )
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except OSError as exc:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            try:
                new_target.rmdir()
            except OSError:
                pass
            raise AgentError(
                503,
                f"Unable to stage the new fstab before formatting: {exc}",
            ) from exc

        unit_name = command(
            [SYSTEMD_ESCAPE, "--path", "--suffix=mount", str(old_target)],
            timeout=10,
        )
        command([SYSTEMCTL, "stop", unit_name], timeout=60)
        if os.path.ismount(old_target):
            raise AgentError(
                409,
                "Unable to unmount the managed filesystem; disk was not formatted",
            )

        try:
            command(
                [MKFS_EXT4, "-F", "-L", "SMB-DATA", "-U", new_uuid, partition_path],
                timeout=180,
            )
        except AgentError as exc:
            # mkfs may have partially changed ext4 metadata even when the old
            # UUID is still readable. Never remount automatically after a
            # failed format; preserve the staged file for explicit recovery.
            preserve_temporary = True
            try:
                current_uuid = command(
                    [BLKID, "-s", "UUID", "-o", "value", partition_path],
                    timeout=10,
                )
            except AgentError:
                current_uuid = "unavailable"
            raise AgentError(
                500,
                f"mkfs failed; filesystem UUID currently reports {current_uuid}; disk remains unmounted and staged fstab is retained at {temporary}",
            ) from exc

        preserve_temporary = True
        try:
            verified_uuid = command(
                [BLKID, "-s", "UUID", "-o", "value", partition_path],
                timeout=10,
            )
        except AgentError as exc:
            raise AgentError(
                500,
                f"Filesystem was recreated with requested UUID {new_uuid}, but verification failed; staged fstab retained at {temporary}: {exc}",
            ) from exc
        if verified_uuid != new_uuid:
            raise AgentError(
                500,
                f"Filesystem was recreated but its UUID is unexpected ({verified_uuid}); staged fstab retained at {temporary}",
            )

        try:
            os.replace(temporary, FSTAB)
            temporary = None
        except OSError as exc:
            raise AgentError(
                500,
                f"Filesystem was recreated with UUID {new_uuid}, but fstab replacement failed; staged fstab retained at {temporary}: {exc}",
            ) from exc

        try:
            directory_fd = os.open(
                str(FSTAB.parent),
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0),
            )
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except OSError as exc:
            print(f"Warning: fstab was replaced but directory fsync failed: {exc}", flush=True)

        preserve_temporary = False
    finally:
        if temporary is not None and not preserve_temporary:
            temporary.unlink(missing_ok=True)

    mount_error = None
    try:
        command([SYSTEMCTL, "daemon-reload"], timeout=30)
        new_unit = command(
            [SYSTEMD_ESCAPE, "--path", "--suffix=mount", str(new_target)],
            timeout=10,
        )
        command([SYSTEMCTL, "start", new_unit], timeout=60)
    except AgentError as exc:
        mount_error = str(exc)

    try:
        old_target.rmdir()
    except OSError:
        pass

    return {
        "ok": True,
        "device": device_path,
        "serial": expected_serial,
        "size": expected_size,
        "partition": partition_path,
        "filesystem": "ext4",
        "old_uuid": old_uuid,
        "uuid": new_uuid,
        "mountpoint": str(new_target),
        "mounted": os.path.ismount(new_target),
        "warning": mount_error,
        "message": "Managed disk reformatted",
    }

class Handler(BaseHTTPRequestHandler):
    server_version = "SMBDiskAgent/2.0"

    def send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path != "/v1/disks":
            self.send_error(404)
            return
        try:
            self.send_json(200, inventory())
        except (OSError, subprocess.SubprocessError, ValueError, AgentError) as exc:
            self.send_json(503, {"error": "inventory_failed", "message": str(exc)})

    def do_POST(self):
        if self.path not in {"/v1/disks/prepare", "/v1/disks/reformat", "/v1/disks/mount-existing", "/v1/disks/unmount", "/v1/raid/create", "/v1/raid/mount", "/v1/raid/unmount", "/v1/raid/replace"}:
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 1 or length > MAX_BODY:
                raise AgentError(400, "Invalid request body size")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise AgentError(400, "JSON object required")
            with OPERATION_LOCK.open("w") as lock_file:
                try:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise AgentError(409, "Another disk operation is already running") from exc
                operations = {
                    "/v1/disks/reformat": reformat_disk,
                    "/v1/disks/mount-existing": mount_existing_disk,
                    "/v1/disks/unmount": unmount_existing_disk,
                    "/v1/raid/create": create_raid_array,
                    "/v1/raid/mount": lambda payload: manage_raid_mount(payload, True),
                    "/v1/raid/unmount": lambda payload: manage_raid_mount(payload, False),
                    "/v1/raid/replace": replace_raid1_member,
                }
                result = operations.get(self.path, prepare_disk)(data)
                self.send_json(200, result)
        except AgentError as exc:
            self.send_json(exc.status, {"error": "disk_operation_failed", "message": str(exc)})
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            self.send_json(500, {"error": "disk_operation_failed", "message": str(exc)})

    def do_PUT(self):
        self.send_error(405)

    def do_DELETE(self):
        self.send_error(405)

    def log_message(self, fmt, *args):
        print(fmt % args, flush=True)


class ThreadingUnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True


def restore_managed_mounts():
    try:
        lines = FSTAB.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise RuntimeError("Unable to read fstab during managed disk startup") from exc
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        fields = stripped.split()
        if len(fields) < 4 or not fields[0].startswith("UUID=") or fields[2] != "ext4":
            continue
        uuid = fields[0][5:]
        target = Path(fields[1])
        options = set(fields[3].split(","))
        if not UUID_RE.fullmatch(uuid) or target.parent != MOUNT_ROOT or target.name != uuid or "noauto" not in options:
            continue
        try:
            unit_name = command([SYSTEMD_ESCAPE, "--path", "--suffix=mount", str(target)], timeout=10)
            command([SYSTEMCTL, "start", unit_name], timeout=60)
        except AgentError as exc:
            print(f"Managed disk {uuid} was not mounted: {exc}", flush=True)


def _has_active_apt_sources():
    if APT_SOURCES_LIST.is_file() and not APT_SOURCES_LIST.is_symlink():
        for line in APT_SOURCES_LIST.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith(("deb ", "deb-src ")):
                return True
    if APT_SOURCES_DIR.is_dir():
        for source_file in sorted((*APT_SOURCES_DIR.glob("*.list"), *APT_SOURCES_DIR.glob("*.sources"))):
            if source_file.is_symlink() or not source_file.is_file():
                continue
            content = source_file.read_text(encoding="utf-8")
            if source_file.suffix == ".list":
                if any(line.strip().startswith(("deb ", "deb-src ")) for line in content.splitlines()):
                    return True
            elif re.search(r"(?m)^Types:\s*(?:[^#\n]*\bdeb\b)", content):
                return True
    return False


def ensure_debian_apt_sources():
    """Add official Debian sources only when the installed system has none."""
    if _has_active_apt_sources():
        return False
    if OS_RELEASE.is_symlink() or not OS_RELEASE.is_file():
        raise RuntimeError("Cannot configure Debian repositories: /etc/os-release is unavailable")
    values = {}
    for line in OS_RELEASE.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.partition("=")
        if separator:
            values[key] = value.strip().strip('"').strip("'")
    codename = values.get("VERSION_CODENAME", "")
    if values.get("ID") != "debian" or not re.fullmatch(r"[a-z]+", codename):
        raise RuntimeError(f"Automatic repository setup requires Debian VERSION_CODENAME (ID={values.get('ID')!r}, codename={codename!r})")
    APT_SOURCES_DIR.mkdir(parents=True, exist_ok=True)
    source_file = APT_SOURCES_DIR / "smbkdv-debian.sources"
    if source_file.exists() or source_file.is_symlink():
        raise RuntimeError("Refusing to overwrite existing SMBKDV Debian source configuration")
    content = (
        "Types: deb\n"
        "URIs: http://deb.debian.org/debian\n"
        f"Suites: {codename} {codename}-updates\n"
        "Components: main contrib non-free non-free-firmware\n"
        "Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg\n\n"
        "Types: deb\n"
        "URIs: http://security.debian.org/debian-security\n"
        f"Suites: {codename}-security\n"
        "Components: main contrib non-free non-free-firmware\n"
        "Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg\n"
    )
    fd = os.open(source_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as output:
        output.write(content)
        output.flush()
        os.fsync(output.fileno())
    return True


def ensure_mdadm_available():
    if os.path.isfile(MDADM) and os.access(MDADM, os.X_OK):
        return
    if not os.path.isfile(SYSTEMD_RUN) or not os.path.isfile(APT_GET):
        raise RuntimeError("mdadm is missing and the isolated package installer is unavailable")

    ensure_debian_apt_sources()

    def run_apt(suffix, arguments):
        unit = f"smbkdv-raid-dependency-{suffix}-{os.getpid()}"
        result = subprocess.run(
            [SYSTEMD_RUN, "--wait", "--pipe", "--collect",
             f"--unit={unit}", "--property=TimeoutStartSec=20min",
             "--setenv=DEBIAN_FRONTEND=noninteractive",
             APT_GET, *arguments],
            capture_output=True, text=True, timeout=1200, check=False,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "apt-get failed").strip()
            raise RuntimeError("Unable to install mdadm through the system package manager: " + detail[-1000:])

    run_apt("update", ["-o", "APT::Get::Lock-Timeout=600", "update"])
    run_apt("install", ["-o", "APT::Get::Lock-Timeout=600",
                        "install", "-y", "--no-install-recommends", "mdadm"])
    if not os.path.isfile(MDADM) or not os.access(MDADM, os.X_OK):
        raise RuntimeError("mdadm package installation completed without the mdadm executable")


def main():
    os.makedirs(SOCKET_DIR, mode=0o750, exist_ok=True)
    try:
        ensure_mdadm_available()
    except RuntimeError as exc:
        print(f"RAID dependency unavailable; disk agent will remain online: {exc}", flush=True)
    restore_managed_mounts()
    try:
        if not stat.S_ISSOCK(os.stat(SOCKET_PATH).st_mode):
            raise RuntimeError(f"Refusing to replace non-socket: {SOCKET_PATH}")
        os.unlink(SOCKET_PATH)
    except FileNotFoundError:
        pass
    with ThreadingUnixServer(SOCKET_PATH, Handler) as server:
        os.chmod(SOCKET_PATH, 0o660)
        os.chown(SOCKET_PATH, 0, 0)
        server.serve_forever()


if __name__ == "__main__":
    main()
