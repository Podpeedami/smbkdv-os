#!/usr/bin/env python3
"""Prepare host accounts and Samba configuration before the native SMB Manager starts."""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

STATE_FILE = Path(os.getenv("STATE_FILE", "/opt/smbkdv/state/state.json"))
SAMBA_CONF = Path(os.getenv("SMB_CONF", "/etc/samba/smb.conf"))
SHARES_CONF = Path(os.getenv("SHARES_CONF", "/etc/samba/shares.conf"))
DATA_ROOT = Path(os.getenv("DATA_ROOT", "/srv/samba"))
USER_RE = re.compile(r"^[a-zA-Z0-9._-]{1,32}$")
GROUP_RE = re.compile(r"^[a-zA-Z0-9._-]{1,32}$")


def run(argv: list[str], *, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(argv, check=check, text=True, capture_output=True)


def ensure_data_root() -> None:
    if not DATA_ROOT.is_absolute() or DATA_ROOT == Path("/"):
        raise SystemExit("Unsafe Samba data root path")
    if DATA_ROOT.is_symlink():
        raise SystemExit("Samba data root must not be a symlink")
    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    os.chmod(DATA_ROOT, 0o711)


def without_homes_section(lines: list[str]) -> list[str]:
    """Remove Samba's automatic per-user home shares."""
    result = []
    skip_homes = False

    for line in lines:
        section = re.match(r"^\s*\[([^]]+)\]\s*(?:[;#].*)?$", line)
        if section:
            skip_homes = section.group(1).strip().lower() == "homes"
            if skip_homes:
                continue
        if not skip_homes:
            result.append(line)

    return result


def ensure_runtime_directories(
    run_dir: Path = Path("/run/samba"),
    private_dir: Path = Path("/var/lib/samba/private"),
) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(run_dir, 0o755)
    private_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(private_dir, 0o700)


def ensure_samba_config() -> None:
    SAMBA_CONF.parent.mkdir(parents=True, exist_ok=True)
    SHARES_CONF.parent.mkdir(parents=True, exist_ok=True)
    if not SAMBA_CONF.exists():
        SAMBA_CONF.write_text(
            "[global]\n"
            "    workgroup = WORKGROUP\n"
            "    server string = SMB Manager\n"
            "    security = user\n"
            "    map to guest = Bad User\n"
            "    server min protocol = SMB2\n"
            "    smb ports = 445\n"
            "    load printers = no\n"
            "    disable spoolss = yes\n"
            "    log level = 1\n"
        )
    lines = without_homes_section(SAMBA_CONF.read_text().splitlines())
    output = []
    in_global = False
    global_found = False
    map_written = False
    include_written = False

    def finish_global() -> None:
        nonlocal map_written, include_written
        if in_global:
            if not map_written:
                output.append("    map to guest = Bad User")
                map_written = True
            if not include_written:
                output.append("    include = /etc/samba/shares.conf")
                include_written = True

    for line in lines:
        section = re.match(r"^\s*\[([^]]+)\]\s*(?:[;#].*)?$", line)
        if section:
            finish_global()
            in_global = section.group(1).strip().lower() == "global"
            global_found = global_found or in_global
            output.append(line)
            continue
        if re.match(r"^\s*include\s*=\s*/etc/samba/shares\.conf\s*$", line, re.I):
            if in_global and not include_written:
                output.append("    include = /etc/samba/shares.conf")
                include_written = True
            continue
        if in_global and re.match(r"^\s*map to guest\s*=", line, re.I):
            if not map_written:
                output.append("    map to guest = Bad User")
                map_written = True
            continue
        output.append(line)

    finish_global()
    if not global_found:
        output = [
            "[global]",
            "    workgroup = WORKGROUP",
            "    server string = SMB Manager",
            "    security = user",
            "    map to guest = Bad User",
            "    server min protocol = SMB2",
            "    smb ports = 445",
            "    load printers = no",
            "    disable spoolss = yes",
            "    log level = 1",
            "    include = /etc/samba/shares.conf",
        ] + output
    SAMBA_CONF.write_text("\n".join(output).rstrip() + "\n")
    SHARES_CONF.touch(exist_ok=True)
    ensure_data_root()
    ensure_runtime_directories()


def restore_accounts() -> None:
    if not STATE_FILE.exists():
        return
    try:
        state = json.loads(STATE_FILE.read_text())
    except (OSError, ValueError) as exc:
        raise SystemExit(f"Cannot read SMB Manager state file: {exc}") from exc
    if not isinstance(state, dict):
        raise SystemExit("SMB Manager state must be a JSON object")

    users = state.get("users", [])
    groups = state.get("groups", [])
    if not isinstance(users, list) or not isinstance(groups, list):
        raise SystemExit("SMB Manager users/groups state has an invalid format")

    valid_users = []
    for username in users:
        if not isinstance(username, str) or not USER_RE.fullmatch(username):
            raise SystemExit("Invalid username in SMB Manager state")
        valid_users.append(username)
        if run(["id", "-u", username], check=False).returncode != 0:
            run(["useradd", "-M", "-s", "/usr/sbin/nologin", username])

    for item in groups:
        if isinstance(item, str):
            name, gid, members = item, None, []
        elif isinstance(item, dict):
            name, gid, members = item.get("name"), item.get("gid"), item.get("members", [])
        else:
            raise SystemExit("Invalid group entry in SMB Manager state")
        if not isinstance(name, str) or not GROUP_RE.fullmatch(name):
            raise SystemExit("Invalid group name in SMB Manager state")
        if gid is not None and (not isinstance(gid, int) or gid < 1):
            raise SystemExit("Invalid group GID in SMB Manager state")
        if not isinstance(members, list) or any(member not in valid_users for member in members):
            raise SystemExit("Invalid group members in SMB Manager state")

        result = run(["getent", "group", name], check=False)
        if result.returncode != 0:
            command = ["groupadd"]
            if gid is not None:
                command += ["-g", str(gid)]
            command += ["--", name]
            run(command)
        actual = run(["getent", "group", name]).stdout.strip().split(":")
        if gid is not None and int(actual[2]) != gid:
            raise SystemExit(f"Managed group GID mismatch for {name}")
        for member in members:
            run(["usermod", "-aG", name, member])


def main() -> None:
    if os.geteuid() != 0:
        raise SystemExit("This preparation step must run as root")
    ensure_samba_config()
    restore_accounts()
    run(["testparm", "-s", str(SAMBA_CONF)])


if __name__ == "__main__":
    main()
