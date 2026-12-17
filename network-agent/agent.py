#!/usr/bin/env python3
"""Read-only network inventory agent for SMBKDV OS."""
import json
import re
import os
import socket
import stat
import socketserver
import subprocess
from pathlib import Path
from http.server import BaseHTTPRequestHandler

SOCKET_DIR = "/run/smb-network-agent"
SOCKET_PATH = os.path.join(SOCKET_DIR, "agent.sock")

IP = "/usr/sbin/ip"
RESOLVECTL = "/usr/bin/resolvectl"
SYSTEMCTL = "/usr/bin/systemctl"


def command(argv, timeout=5):
    try:
        result = subprocess.run(
            argv, capture_output=True, text=True,
            encoding="utf-8", errors="replace",
            timeout=timeout, check=False,
        )
        return result.stdout if result.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""



def command_stdout(argv, timeout=5):
    """Return stdout even when a command uses a non-zero status code."""
    try:
        result = subprocess.run(
            argv, capture_output=True, text=True,
            encoding="utf-8", errors="replace",
            timeout=timeout, check=False,
        )
        return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""

def json_command(argv):
    output = command(argv)
    if not output:
        return []
    try:
        value = json.loads(output)
        return value if isinstance(value, list) else []
    except (ValueError, TypeError):
        return []


def is_physical_ethernet(name):
    """Identify physical Ethernet interfaces, excluding Wi-Fi and virtual links."""
    if not isinstance(name, str) or not re.fullmatch(
        r"[A-Za-z0-9_.-]{1,15}", name
    ):
        return False

    interface = Path("/sys/class/net") / name
    try:
        if not (interface / "device").exists():
            return False
        if (interface / "wireless").exists():
            return False
        if (interface / "type").read_text(encoding="ascii").strip() != "1":
            return False
        return True
    except (OSError, UnicodeError):
        return False


def parse_dns_by_interface(output):
    """Parse per-link DNS from resolvectl dns output."""
    dns_by_interface = {}

    for line in output.splitlines():
        match = re.match(
            r"^\s*Link\s+\d+\s+\(([^)]+)\):\s*(.*)$",
            line,
        )
        if match:
            name, servers = match.groups()
            dns_by_interface[name] = servers.split()
            continue

        match = re.match(
            r"^\s*([A-Za-z0-9_.-]{1,15}):\s*(.*)$",
            line,
        )
        if match and match.group(1) != "Global":
            name, servers = match.groups()
            dns_by_interface[name] = servers.split()

    return dns_by_interface


def inventory():
    links = json_command([IP, "-j", "address", "show"])
    routes4 = json_command([IP, "-j", "-4", "route", "show", "default"])
    routes6 = json_command([IP, "-j", "-6", "route", "show", "default"])

    gateways = {}
    for route in routes4 + routes6:
        dev = route.get("dev")
        gateway = route.get("gateway")
        if dev and gateway:
            gateways.setdefault(dev, []).append(gateway)

    dns_output = command([RESOLVECTL, "dns"])
    dns_by_interface = parse_dns_by_interface(dns_output)

    interfaces = []
    for link in links:
        name = link.get("ifname", "")
        if not name:
            continue
        interfaces.append({
            "name": name,
            "physical_ethernet": is_physical_ethernet(name),
            "state": link.get("operstate", "unknown"),
            "mac": link.get("address", ""),
            "addresses": [
                {
                    "address": item.get("local", ""),
                    "prefix": item.get("prefixlen"),
                    "family": item.get("family", ""),
                }
                for item in link.get("addr_info", [])
                if item.get("local")
            ],
            "gateways": gateways.get(name, []),
            "dns": dns_by_interface.get(name, []),
        })

    networkd = command_stdout([SYSTEMCTL, "is-active", "systemd-networkd.service"])
    if networkd not in {"active", "inactive", "failed", "activating", "deactivating"}:
        networkd = "unknown"
    return {
        "interfaces": interfaces,
        "networkd": networkd,
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "SMBNetworkAgent/1.0"

    def send_json(self, status, payload):
        body = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path != "/v1/network":
            self.send_json(404, {"error": "not_found"})
            return
        try:
            self.send_json(200, inventory())
        except Exception:
            self.send_json(503, {"error": "inventory_failed"})

    def do_POST(self):
        self.send_json(405, {"error": "read_only"})

    def do_PUT(self):
        self.send_json(405, {"error": "read_only"})

    def do_DELETE(self):
        self.send_json(405, {"error": "read_only"})

    def log_message(self, fmt, *args):
        pass


class ThreadingUnixServer(
    socketserver.ThreadingMixIn, socketserver.UnixStreamServer
):
    daemon_threads = True
    allow_reuse_address = True


def main():
    os.makedirs(SOCKET_DIR, mode=0o750, exist_ok=True)
    try:
        info = os.lstat(SOCKET_PATH)
        if not stat.S_ISSOCK(info.st_mode):
            raise RuntimeError("Refusing to replace non-socket path")
        os.unlink(SOCKET_PATH)
    except FileNotFoundError:
        pass

    with ThreadingUnixServer(SOCKET_PATH, Handler) as server:
        os.chmod(SOCKET_PATH, 0o660)
        os.chown(SOCKET_PATH, 0, 0)
        server.serve_forever()


if __name__ == "__main__":
    main()
