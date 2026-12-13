#!/usr/bin/env python3
"""Read-only SMBKDV OS web dashboard."""
from __future__ import annotations

import argparse
import hmac
import json
import os
import shutil
import socket
import subprocess
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
INDEX = ROOT / "index.html"


def command(argv: list[str], timeout: float = 4.0) -> str:
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
        return result.stdout.strip() if result.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def service_state(name: str) -> str:
    value = command(["/usr/bin/systemctl", "is-active", name])
    return value or "unknown"


def system_status() -> dict:
    try:
        uptime_seconds = int(float(Path("/proc/uptime").read_text().split()[0]))
    except (OSError, ValueError, IndexError):
        uptime_seconds = 0

    memory = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, raw = line.split(":", 1)
            if key in {"MemTotal", "MemAvailable"}:
                memory[key] = int(raw.strip().split()[0]) * 1024
    except (OSError, ValueError):
        pass
    mem_total = memory.get("MemTotal", 0)
    mem_available = memory.get("MemAvailable", 0)

    try:
        load = [round(float(x), 2) for x in Path("/proc/loadavg").read_text().split()[:3]]
    except (OSError, ValueError):
        load = []

    try:
        os_release = {}
        for line in Path("/etc/os-release").read_text().splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                os_release[key] = value.strip().strip('"')
        os_name = os_release.get("PRETTY_NAME", "Debian")
    except OSError:
        os_name = "Debian"

    disks_raw = command([
        "/usr/bin/lsblk", "-J", "-b",
        "-o", "NAME,PATH,SIZE,TYPE,FSTYPE,LABEL,MOUNTPOINTS,MODEL,SERIAL,TRAN",
    ])
    try:
        disks = json.loads(disks_raw).get("blockdevices", []) if disks_raw else []
    except json.JSONDecodeError:
        disks = []

    addresses = []
    ip_raw = command(["/usr/sbin/ip", "-j", "-4", "address", "show"])
    if ip_raw:
        try:
            for interface in json.loads(ip_raw):
                for info in interface.get("addr_info", []):
                    address = info.get("local")
                    if address and not address.startswith("127."):
                        addresses.append({"interface": interface.get("ifname", ""), "address": address})
        except (json.JSONDecodeError, TypeError):
            pass
    if not addresses:
        try:
            addresses.append({"interface": socket.gethostname(), "address": socket.gethostbyname(socket.gethostname())})
        except OSError:
            pass

    smb_state = command(["/usr/bin/docker", "inspect", "--format={{.State.Status}}", "smb-manager"])
    services = {
        "Docker": service_state("docker.service"),
        "SMB Manager": "active" if smb_state == "running" else ("inactive" if smb_state else "unknown"),
        "Disk agent": service_state("smb-disk-agent.service"),
        "Disk mount root": service_state("smb-disk-mount-root.service"),
        "Dashboard": "active",
    }
    containers = []
    docker_raw = command(["/usr/bin/docker", "ps", "--format", "{{json .}}"])
    for line in docker_raw.splitlines():
        try:
            item = json.loads(line)
            containers.append({
                "name": item.get("Names", ""),
                "image": item.get("Image", ""),
                "status": item.get("Status", ""),
                "ports": item.get("Ports", ""),
            })
        except json.JSONDecodeError:
            continue

    return {
        "hostname": socket.gethostname(),
        "os": os_name,
        "uptime_seconds": uptime_seconds,
        "load": load,
        "memory": {
            "total_bytes": mem_total,
            "available_bytes": mem_available,
            "used_bytes": max(0, mem_total - mem_available),
        },
        "addresses": addresses,
        "disks": disks,
        "services": services,
        "containers": containers,
        "sampled_at": int(time.time()),
    }


def management_details() -> dict:
    """Read-only extended inventory for the dashboard's management pages."""
    status = system_status()
    filesystems = []
    def walk(nodes):
        for node in nodes or []:
            for mountpoint in node.get("mountpoints") or []:
                if not mountpoint:
                    continue
                try:
                    usage = shutil.disk_usage(mountpoint)
                    filesystems.append({
                        "device": node.get("path") or node.get("name", ""),
                        "mountpoint": mountpoint,
                        "total_bytes": usage.total,
                        "used_bytes": usage.used,
                        "free_bytes": usage.free,
                    })
                except OSError:
                    continue
            walk(node.get("children"))
    walk(status.get("disks", []))

    network = []
    raw_links = command(["/usr/sbin/ip", "-j", "address", "show"])
    if raw_links:
        try:
            for link in json.loads(raw_links):
                network.append({
                    "name": link.get("ifname", ""),
                    "state": link.get("operstate", "unknown"),
                    "mac": link.get("address", ""),
                    "addresses": [a.get("local", "") for a in link.get("addr_info", []) if a.get("local")],
                })
        except (json.JSONDecodeError, TypeError):
            pass

    unit_names = [
        "smbd.service", "nmbd.service", "docker.service",
        "smb-disk-agent.service", "smb-disk-mount-root.service",
        "smbkdv-dashboard.service",
    ]
    units = {name: service_state(name) for name in unit_names}
    logs = command(["/usr/bin/journalctl", "-n", "80", "--no-pager", "-o", "short-iso"], timeout=8.0)
    updates_raw = command(["/usr/bin/apt-get", "-s", "upgrade"], timeout=12.0)
    updates = sum(1 for line in updates_raw.splitlines() if line.startswith("Inst "))
    return {
        "filesystems": filesystems,
        "network_interfaces": network,
        "systemd_units": units,
        "recent_logs": logs.splitlines()[-80:],
        "available_updates": updates,
        "sampled_at": int(time.time()),
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "SMBKDV-Dashboard/0.1"
    sys_version = ""

    def log_message(self, fmt: str, *args) -> None:
        print("%s - %s" % (self.address_string(), fmt % args), flush=True)

    def send_bytes(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/healthz":
            self.send_bytes(200, "text/plain; charset=utf-8", b"ok\n")
            return
        if path == "/":
            try:
                self.send_bytes(200, "text/html; charset=utf-8", INDEX.read_bytes())
            except OSError:
                self.send_bytes(500, "text/plain; charset=utf-8", b"Dashboard UI is missing\n")
            return
        if path == "/api/details":
            expected = os.environ.get("ADMIN_TOKEN", "")
            supplied = self.headers.get("X-Admin-Token", "")
            if not expected or not hmac.compare_digest(supplied, expected):
                self.send_bytes(401, "application/json; charset=utf-8", b'{"error":"unauthorized"}')
                return
            body = json.dumps(management_details(), ensure_ascii=False).encode("utf-8")
            self.send_bytes(200, "application/json; charset=utf-8", body)
            return
        if path == "/api/status":
            expected = os.environ.get("ADMIN_TOKEN", "")
            supplied = self.headers.get("X-Admin-Token", "")
            if not expected or not hmac.compare_digest(supplied, expected):
                self.send_bytes(401, "application/json; charset=utf-8", b'{"error":"unauthorized"}')
                return
            body = json.dumps(system_status(), ensure_ascii=False).encode("utf-8")
            self.send_bytes(200, "application/json; charset=utf-8", body)
            return
        self.send_bytes(404, "text/plain; charset=utf-8", b"not found\n")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()
    if not os.environ.get("ADMIN_TOKEN"):
        raise SystemExit("ADMIN_TOKEN is required")
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"SMBKDV dashboard listening on {args.host}:{args.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
