#!/usr/bin/env python3
"""SMBKDV OS dashboard with authenticated, allowlisted management actions."""
from __future__ import annotations

import argparse
import ctypes
import ctypes.util
import hmac
import http.client
import json
import mimetypes
import os
import re
import urllib.error
import urllib.request
import shutil
import socket
import subprocess
import time
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parent
INDEX = ROOT / "index.html"
FRONTEND_DIST = ROOT.parent / "vendor" / "smb-manager" / "frontend" / "dist"
SMB_ASSETS = ROOT / "smb-manager-ui" / "assets"
if not SMB_ASSETS.is_dir() and (FRONTEND_DIST / "assets").is_dir():
    SMB_ASSETS = FRONTEND_DIST / "assets"

_cpu_lock = threading.Lock()
_cpu_previous = None


def cpu_status() -> dict:
    global _cpu_previous

    try:
        line = next(
            item for item in Path("/proc/stat").read_text().splitlines()
            if item.startswith("cpu ")
        )
        values = [int(value) for value in line.split()[1:]]
        total = sum(values)
        idle = values[3] + (values[4] if len(values) > 4 else 0)
    except (OSError, ValueError, IndexError, StopIteration):
        return {"percent": None, "logical_cores": os.cpu_count() or 1}

    with _cpu_lock:
        previous = _cpu_previous
        _cpu_previous = (total, idle)

    percent = None
    if previous is not None:
        delta_total = total - previous[0]
        delta_idle = idle - previous[1]
        if delta_total > 0 and 0 <= delta_idle <= delta_total:
            percent = round(
                max(0, min(100, (delta_total - delta_idle) / delta_total * 100)),
                1,
            )

    return {
        "percent": percent,
        "logical_cores": os.cpu_count() or 1,
        "temperature": cpu_temperature_status(),
    }



def virtualization_type() -> str | None:
    """Return the VM type when the system is running inside a virtual machine."""
    try:
        result = subprocess.run(
            ["systemd-detect-virt", "--vm"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=1,
            check=False,
        )
        detected = result.stdout.strip().lower()
        if result.returncode == 0 and detected and detected != "none":
            return detected
    except (OSError, subprocess.SubprocessError):
        pass

    try:
        detected = Path("/sys/hypervisor/type").read_text().strip().lower()
        if detected:
            return detected
    except OSError:
        pass

    try:
        cpuinfo = Path("/proc/cpuinfo").read_text(errors="replace")
        if re.search(r"^flags\s*:.*\bhypervisor\b", cpuinfo, re.MULTILINE):
            return "unknown"
    except OSError:
        pass

    return None


def cpu_temperature_status(base: Path | None = None) -> dict:
    """Read a plausible CPU package temperature from supported hwmon sensors."""
    base = base or Path("/sys/class/hwmon")
    invalid_source = None

    try:
        for hwmon in base.glob("hwmon*"):
            try:
                sensor = (hwmon / "name").read_text().strip()

                if sensor == "coretemp":
                    candidates = []
                    for label_file in hwmon.glob("temp*_label"):
                        if label_file.read_text().strip() == "Package id 0":
                            candidates.append(
                                hwmon / (label_file.name.removesuffix("_label") + "_input")
                            )
                elif sensor == "k10temp":
                    candidates = [hwmon / "temp1_input"]
                else:
                    continue

                for input_file in candidates:
                    raw = int(input_file.read_text().strip())
                    temperature = raw / 1000

                    # Reject implausibly low readings (including the 2.5 C
                    # values reported by some older AMD sensors) and bad highs.
                    if 10 <= temperature <= 120:
                        return {
                            "celsius": round(temperature, 1),
                            "source": sensor,
                            "reason": None,
                        }

                    invalid_source = sensor
            except (OSError, ValueError):
                continue
    except OSError:
        pass

    if invalid_source:
        return {
            "celsius": None,
            "source": invalid_source,
            "reason": "invalid_reading",
        }

    if virtualization_type():
        return {"celsius": None, "source": None, "reason": "virtual_machine"}

    return {"celsius": None, "source": None, "reason": "not_found"}


def command(argv: list[str], timeout: float = 4.0) -> str:
    try:
        result = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False)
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

    services = {
        "SMB Manager": service_state("smb-manager.service"),
        "Samba": service_state("smbd.service"),
        "NetBIOS": service_state("nmbd.service"),
        "Disk agent": service_state("smb-disk-agent.service"),
        "Disk mount root": service_state("smb-disk-mount-root.service"),
        "Dashboard": service_state("smbkdv-dashboard.service"),
    }

    return {
        "hostname": socket.gethostname(),
        "os": os_name,
        "uptime_seconds": uptime_seconds,
        "cpu": cpu_status(),
        "load": load,
        "memory": {
            "total_bytes": mem_total,
            "available_bytes": mem_available,
            "used_bytes": max(0, mem_total - mem_available),
        },
        "addresses": addresses,
        "disks": disks,
        "services": services,
        "sampled_at": int(time.time()),
    }


NETWORK_AGENT_SOCKET = "/run/smb-network-agent/agent.sock"


NETWORK_CONFIG_AGENT_SOCKET = "/run/smb-network-config-agent/agent.sock"
NETWORK_CONFIG_ROUTES = {
    "/api/network/apply": "/v1/apply",
    "/api/network/confirm": "/v1/confirm",
    "/api/network/rollback": "/v1/rollback",
}


def network_config_request(agent_path: str, data: dict) -> tuple[int, dict]:
    """Send one allowlisted request to the privileged network configuration agent."""
    if agent_path not in NETWORK_CONFIG_ROUTES.values():
        raise ValueError("Unsupported network configuration operation")
    if not isinstance(data, dict):
        raise ValueError("Request must be an object")

    body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(body) > 8192:
        raise ValueError("Request body is too large")

    sock = None
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(10.0)
        sock.connect(NETWORK_CONFIG_AGENT_SOCKET)
        request = (
            f"POST {agent_path} HTTP/1.0\r\n"
            "Host: localhost\r\n"
            "Content-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n"
            "\r\n"
        ).encode("ascii") + body
        sock.sendall(request)

        response = http.client.HTTPResponse(sock)
        response.begin()
        raw = response.read(65537)
        if len(raw) > 65536:
            return 502, {"error": "agent_response_too_large"}

        result = json.loads(raw.decode("utf-8"))
        if not isinstance(result, dict):
            return 502, {"error": "invalid_agent_response"}
        return response.status, result
    except (OSError, socket.timeout, http.client.HTTPException):
        return 503, {"error": "network_configuration_agent_unavailable"}
    except (UnicodeError, ValueError, TypeError):
        return 502, {"error": "invalid_network_configuration_agent_response"}
    finally:
        if sock is not None:
            sock.close()



UPDATER_SOCKET = "/run/smbkdv-updater/updater.sock"
UPDATER_ACTIONS = {"status", "check", "prepare", "install", "job_status"}


def updater_socket_request(data: dict) -> tuple[int, dict]:
    """Send one bounded request to the local OTA updater over its Unix socket."""
    if not isinstance(data, dict):
        return 400, {"error": "invalid_request"}

    action = data.get("action")
    if not isinstance(action, str) or action not in UPDATER_ACTIONS:
        return 400, {"error": "unsupported_action"}

    expected_fields = {
        "status": {"action"},
        "check": {"action"},
        "prepare": {"action"},
        "install": {"action", "plan_id", "confirm_version"},
        "job_status": {"action", "job_id"},
    }[action]
    if set(data) != expected_fields:
        return 400, {"error": "invalid_request_fields"}

    if action == "job_status":
        job_id = data.get("job_id")
        if not isinstance(job_id, str) or not re.fullmatch(r"[0-9a-f]{32}", job_id):
            return 400, {"error": "invalid_job_id"}

    if action == "install":
        plan_id = data.get("plan_id")
        version = data.get("confirm_version")
        if not isinstance(plan_id, str) or not re.fullmatch(r"[0-9a-f]{32}", plan_id):
            return 400, {"error": "invalid_plan_id"}
        if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
            return 400, {"error": "invalid_confirmation_version"}

    payload = json.dumps(data, separators=(",", ":")).encode("utf-8") + b"\n"
    if len(payload) > 8192:
        return 400, {"error": "request_too_large"}

    timeout = 300.0 if action == "prepare" else 10.0
    sock = None
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        sock.connect(UPDATER_SOCKET)
        sock.sendall(payload)

        response = bytearray()
        while len(response) <= 65536:
            chunk = sock.recv(min(4096, 65537 - len(response)))
            if not chunk:
                break
            response.extend(chunk)

        if len(response) > 65536 or not response.endswith(b"\n"):
            return 502, {"error": "invalid_updater_response"}
        if response.count(b"\n") != 1:
            return 502, {"error": "invalid_updater_response"}

        result = json.loads(response[:-1].decode("utf-8"))
        if not isinstance(result, dict):
            return 502, {"error": "invalid_updater_response"}
        return 200, result
    except (OSError, socket.timeout):
        return 503, {"error": "updater_unavailable"}
    except (UnicodeError, ValueError, TypeError):
        return 502, {"error": "invalid_updater_response"}
    finally:
        if sock is not None:
            sock.close()


def handle_updater_action(handler: BaseHTTPRequestHandler) -> bool:
    """Authenticate dashboard requests and proxy only fixed OTA actions."""
    if urlparse(handler.path).path != "/api/updates":
        return False

    expected = os.environ.get("ADMIN_TOKEN", "")
    supplied = handler.headers.get("X-Admin-Token", "")
    if not expected or not hmac.compare_digest(supplied, expected):
        handler.send_bytes(
            401, "application/json; charset=utf-8",
            b'{"error":"unauthorized"}',
        )
        return True

    try:
        length_text = handler.headers.get("Content-Length", "")
        if not length_text.isdigit():
            raise ValueError("invalid content length")
        length = int(length_text)
        if length < 1 or length > 8192:
            raise ValueError("invalid request size")
        data = json.loads(handler.rfile.read(length).decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("request must be an object")
    except (ValueError, UnicodeError, json.JSONDecodeError):
        handler.send_bytes(
            400, "application/json; charset=utf-8",
            b'{"error":"invalid_request"}',
        )
        return True

    status, result = updater_socket_request(data)
    handler.send_bytes(
        status,
        "application/json; charset=utf-8",
        json.dumps(result, ensure_ascii=False).encode("utf-8"),
    )
    return True


def handle_network_config_action(handler: BaseHTTPRequestHandler) -> bool:
    """Authenticate and proxy allowlisted network configuration operations."""
    path = urlparse(handler.path).path
    agent_path = NETWORK_CONFIG_ROUTES.get(path)
    if agent_path is None:
        return False

    expected = os.environ.get("ADMIN_TOKEN", "")
    supplied = handler.headers.get("X-Admin-Token", "")
    if not expected or not hmac.compare_digest(supplied, expected):
        handler.send_bytes(
            401, "application/json; charset=utf-8",
            b'{"error":"unauthorized"}',
        )
        return True

    try:
        length_text = handler.headers.get("Content-Length", "")
        if not length_text.isdigit():
            raise ValueError("invalid content length")
        length = int(length_text)
        if length > 8192:
            raise ValueError("request body is too large")
        if length == 0:
            data = {}
        else:
            data = json.loads(handler.rfile.read(length).decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("request must be an object")
    except (ValueError, UnicodeError, json.JSONDecodeError):
        handler.send_bytes(
            400, "application/json; charset=utf-8",
            b'{"error":"invalid JSON body"}',
        )
        return True

    status, result = network_config_request(agent_path, data)
    handler.send_bytes(
        status,
        "application/json; charset=utf-8",
        json.dumps(result, ensure_ascii=False).encode("utf-8"),
    )
    return True


def network_agent_inventory() -> dict | None:
    """Read inventory from the isolated, read-only network agent."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(3.0)
        sock.connect(NETWORK_AGENT_SOCKET)
        sock.sendall(
            b"GET /v1/network HTTP/1.0\r\n"
            b"Host: localhost\r\n"
            b"Connection: close\r\n\r\n"
        )
        response = http.client.HTTPResponse(sock)
        response.begin()
        if response.status != 200:
            return None
        body = response.read(1024 * 1024 + 1)
        if len(body) > 1024 * 1024:
            return None
        data = json.loads(body.decode("utf-8"))
        if not isinstance(data, dict):
            return None
        if not isinstance(data.get("interfaces"), list):
            return None
        if not isinstance(data.get("networkd"), str):
            return None
        return data
    except (OSError, socket.timeout, http.client.HTTPException,
            UnicodeError, ValueError, TypeError):
        return None
    finally:
        sock.close()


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

    agent_data = network_agent_inventory()
    network = []
    if agent_data is not None:
        for link in agent_data["interfaces"]:
            if not isinstance(link, dict):
                continue
            addresses = []
            for item in link.get("addresses", []):
                if not isinstance(item, dict):
                    continue
                address = item.get("address")
                prefix = item.get("prefix")
                if isinstance(address, str) and address:
                    addresses.append(
                        f"{address}/{prefix}" if isinstance(prefix, int) else address
                    )
            network.append({
                "name": link.get("name", ""),
                "physical_ethernet": link.get("physical_ethernet") is True,
                "state": link.get("state", "unknown"),
                "mac": link.get("mac", ""),
                "addresses": addresses,
                "gateways": link.get("gateways", []),
                "dns": link.get("dns", []),
            })
    else:
        # Fallback for installations where the network agent is unavailable.
        raw_links = command(["/usr/sbin/ip", "-j", "address", "show"])
        if raw_links:
            try:
                for link in json.loads(raw_links):
                    network.append({
                        "name": link.get("ifname", ""),
                        "physical_ethernet": False,
                        "state": link.get("operstate", "unknown"),
                        "mac": link.get("address", ""),
                        "addresses": [
                            a.get("local", "")
                            for a in link.get("addr_info", [])
                            if a.get("local")
                        ],
                        "gateways": [],
                        "dns": [],
                    })
            except (json.JSONDecodeError, TypeError):
                pass

    unit_names = [
        "smb-manager.service", "smbd.service", "nmbd.service",
        "smb-disk-agent.service", "smb-disk-mount-root.service",
        "smbkdv-dashboard.service", "smb-network-agent.service",
    ]
    units = {name: service_state(name) for name in unit_names}
    logs = command(["/usr/bin/journalctl", "-n", "80", "--no-pager", "-o", "short-iso"], timeout=8.0)
    updates_raw = command(["/usr/bin/apt-get", "-s", "upgrade"], timeout=12.0)
    updates = sum(1 for line in updates_raw.splitlines() if line.startswith("Inst "))
    return {
        "filesystems": filesystems,
        "network_interfaces": network,
        "networkd": agent_data.get("networkd", "unknown") if agent_data else "unknown",
        "systemd_units": units,
        "recent_logs": logs.splitlines()[-80:],
        "available_updates": updates,
        "sampled_at": int(time.time()),
    }



SMB_API = "http://127.0.0.1:8082"
SMB_ROUTES = {
    "GET": (
        re.compile(r"^/api/(?:info|storages|storages/stats|disks|users|groups|shares)$"),
        re.compile(r"^/api/shares/[A-Za-z0-9._-]{1,64}/acl$"),
        re.compile(r"^/api/files/(?:list|download)$"),
    ),
    "POST": (
        re.compile(r"^/api/raid/(?:create|mount|unmount|replace)$"),
        re.compile(r"^/api/disks/(?:prepare|reformat|mount-existing|unmount)$"),
        re.compile(r"^/api/(?:users|groups|shares)$"),
        re.compile(r"^/api/groups/[A-Za-z0-9._-]{1,32}/members$"),
        re.compile(r"^/api/files/(?:mkdir|rename|upload|transfer)$"),
    ),
    "PUT": (
        re.compile(r"^/api/users/[A-Za-z0-9._-]{1,32}/password$"),
        re.compile(r"^/api/shares/[A-Za-z0-9._-]{1,64}/(?:settings|access|groups)$"),
    ),
    "DELETE": (
        re.compile(r"^/api/users/[A-Za-z0-9._-]{1,32}$"),
        re.compile(r"^/api/groups/[A-Za-z0-9._-]{1,32}$"),
        re.compile(r"^/api/groups/[A-Za-z0-9._-]{1,32}/members/[A-Za-z0-9._-]{1,32}$"),
        re.compile(r"^/api/shares/[A-Za-z0-9._-]{1,64}$"),
        re.compile(r"^/api/shares/[A-Za-z0-9._-]{1,64}/access/[A-Za-z0-9._-]{1,32}$"),
        re.compile(r"^/api/shares/[A-Za-z0-9._-]{1,64}/groups/[A-Za-z0-9._-]{1,32}$"),
        re.compile(r"^/api/files/delete$"),
    ),
}


def smb_query_allowed(method: str, upstream_path: str, query: str = "") -> bool:
    if (method, upstream_path) in {
        ("GET", "/api/files/list"),
        ("GET", "/api/files/download"),
        ("POST", "/api/files/upload"),
        ("DELETE", "/api/files/delete"),
    }:
        return True

    if method == "GET" and re.fullmatch(
        r"/api/shares/[A-Za-z0-9._-]{1,64}/acl", upstream_path
    ):
        return query in {"recursive=true", "recursive=false"}

    return False


def proxy_smb_api(handler: BaseHTTPRequestHandler, method: str) -> bool:
    parsed = urlparse(handler.path)
    direct_api = False
    if parsed.path.startswith("/smb-manager/api/"):
        upstream_path = parsed.path[len("/smb-manager"):]
    elif parsed.path.startswith("/api/smb/"):
        upstream_path = parsed.path[len("/api/smb"):]
    elif parsed.path.startswith("/api/"):
        upstream_path = parsed.path
        direct_api = True
    else:
        return False

    allowed = any(pattern.fullmatch(upstream_path) for pattern in SMB_ROUTES.get(method, ()))
    query_allowed = smb_query_allowed(method, upstream_path, parsed.query)
    if not allowed or (parsed.query and not query_allowed):
        if direct_api:
            return False
        handler.send_bytes(404, "application/json; charset=utf-8", b'{"error":"unsupported endpoint"}')
        return True

    expected = os.environ.get("ADMIN_TOKEN", "")
    supplied = handler.headers.get("X-Admin-Token", "")
    if not expected or not hmac.compare_digest(supplied, expected):
        handler.send_bytes(401, "application/json; charset=utf-8", b'{"error":"unauthorized"}')
        return True

    body = b""
    content_type = handler.headers.get("Content-Type", "")
    if method in {"POST", "PUT", "DELETE"}:
        try:
            length = int(handler.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if length < 0 or length > 128 * 1024 * 1024:
            handler.send_bytes(413, "application/json; charset=utf-8", b'{"error":"request body too large"}')
            return True
        body = handler.rfile.read(length) if length else b""
        if body and ("application/json" in content_type or "+json" in content_type):
            try:
                json.loads(body)
            except (UnicodeDecodeError, json.JSONDecodeError):
                handler.send_bytes(400, "application/json; charset=utf-8", b'{"error":"invalid JSON"}')
                return True

    headers = {"X-Admin-Token": expected, "Accept": "*/*"}
    if content_type:
        headers["Content-Type"] = content_type
    request = urllib.request.Request(
        SMB_API + upstream_path + (("?" + parsed.query) if parsed.query else ""),
        data=body if method in {"POST", "PUT", "DELETE"} and body else None,
        headers=headers,
        method=method,
    )
    limit = 128 * 1024 * 1024 if upstream_path.endswith("/download") else 8 * 1024 * 1024
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            payload = response.read(limit + 1)
            status = response.status
            response_type = response.headers.get("Content-Type", "application/json; charset=utf-8")
    except urllib.error.HTTPError as exc:
        payload = exc.read(8 * 1024 * 1024 + 1)
        status = exc.code
        response_type = exc.headers.get("Content-Type", "application/json; charset=utf-8")
    except (OSError, TimeoutError):
        handler.send_bytes(503, "application/json; charset=utf-8", b'{"error":"SMB Manager is unavailable"}')
        return True
    if len(payload) > limit:
        handler.send_bytes(502, "application/json; charset=utf-8", b'{"error":"upstream response too large"}')
        return True
    handler.send_bytes(status, response_type, payload)
    return True


def dashboard_index_bytes() -> bytes:
    page = INDEX.read_bytes()
    js_placeholder = b"__SMB_MANAGER_JS_ASSET__"
    css_placeholder = b"__SMB_MANAGER_CSS_ASSET__"

    if js_placeholder not in page and css_placeholder not in page:
        return page

    markup = (FRONTEND_DIST / "index.html").read_text(encoding="utf-8")
    js_matches = re.findall(r'<script[^>]+src="([^"]+[.]js)"', markup)
    css_matches = re.findall(r'<link[^>]+href="([^"]+[.]css)"', markup)

    if len(js_matches) != 1 or len(css_matches) != 1:
        raise RuntimeError("Не удалось определить JS/CSS assets SMB Manager")

    js_name = Path(js_matches[0]).name
    css_name = Path(css_matches[0]).name
    if not (SMB_ASSETS / js_name).is_file() or not (SMB_ASSETS / css_name).is_file():
        raise RuntimeError("Собранные JS/CSS assets SMB Manager не найдены")

    if page.count(js_placeholder) != 1 or page.count(css_placeholder) != 1:
        raise RuntimeError("Некорректные placeholders SMB Manager в dashboard")

    return (
        page.replace(js_placeholder, js_name.encode("utf-8"))
            .replace(css_placeholder, css_name.encode("utf-8"))
    )


def serve_smb_asset(handler: BaseHTTPRequestHandler, path: str) -> bool:
    prefix = "/smb-manager/assets/"
    if not path.startswith(prefix):
        return False
    relative = Path(unquote(path[len(prefix):]))
    if relative.is_absolute() or not relative.parts or any(part in {"", ".", ".."} for part in relative.parts):
        handler.send_bytes(404, "text/plain; charset=utf-8", b"not found\\n")
        return True
    root = SMB_ASSETS.resolve()
    try:
        candidate = (root / relative).resolve()
        candidate.relative_to(root)
    except (OSError, ValueError):
        handler.send_bytes(404, "text/plain; charset=utf-8", b"not found\\n")
        return True
    if not candidate.is_file():
        handler.send_bytes(404, "text/plain; charset=utf-8", b"not found\\n")
        return True
    content_type = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
    try:
        handler.send_bytes(200, content_type, candidate.read_bytes())
    except OSError:
        handler.send_bytes(404, "text/plain; charset=utf-8", b"not found\\n")
    return True


def handle_login(handler: BaseHTTPRequestHandler) -> bool:
    if urlparse(handler.path).path != "/api/login":
        return False
    try:
        length = int(handler.headers.get("Content-Length", "0"))
        if length < 1 or length > 8192:
            raise ValueError("invalid body length")
        data = json.loads(handler.rfile.read(length))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        handler.send_bytes(400, "application/json; charset=utf-8", b'{"error":"invalid login request"}')
        return True
    password = data.get("password") if isinstance(data, dict) else None
    expected_hash = os.environ.get("ADMIN_PASSWORD_HASH", "")
    expected_user = os.environ.get("ADMIN_USER", "")
    token = os.environ.get("ADMIN_TOKEN", "")
    valid = False
    if isinstance(password, str) and password and token:
        if expected_hash and expected_user:
            try:
                library = ctypes.util.find_library("crypt") or "libcrypt.so.1"
                crypt_lib = ctypes.CDLL(library)
                crypt_fn = crypt_lib.crypt
                crypt_fn.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
                crypt_fn.restype = ctypes.c_char_p
                candidate = crypt_fn(password.encode("utf-8"), expected_hash.encode("ascii"))
                valid = bool(candidate) and hmac.compare_digest(candidate.decode("ascii"), expected_hash)
            except (OSError, UnicodeError, AttributeError):
                valid = False
        else:
            # Compatibility for older installations where the token itself was entered.
            valid = hmac.compare_digest(password, token)
    if not valid:
        handler.send_bytes(401, "application/json; charset=utf-8", b'{"error":"invalid credentials"}')
        return True
    body = json.dumps({"token": token}).encode("utf-8")
    handler.send_bytes(200, "application/json; charset=utf-8", body)
    return True


def handle_system_action(handler: BaseHTTPRequestHandler) -> bool:
    path = urlparse(handler.path).path
    if path != "/api/actions/service":
        return False

    expected = os.environ.get("ADMIN_TOKEN", "")
    supplied = handler.headers.get("X-Admin-Token", "")
    if not expected or not hmac.compare_digest(supplied, expected):
        handler.send_bytes(401, "application/json; charset=utf-8", b'{"error":"unauthorized"}')
        return True

    try:
        length = int(handler.headers.get("Content-Length", "0"))
        if length < 1 or length > 8192:
            raise ValueError("invalid body length")
        data = json.loads(handler.rfile.read(length))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        handler.send_bytes(400, "application/json; charset=utf-8", b'{"error":"invalid JSON body"}')
        return True

    if not isinstance(data, dict):
        handler.send_bytes(400, "application/json; charset=utf-8", b'{"error":"invalid request"}')
        return True

    name = data.get("name")
    action = data.get("action")
    if not isinstance(action, str) or action not in {"start", "stop", "restart"} or not isinstance(name, str):
        handler.send_bytes(400, "application/json; charset=utf-8", b'{"error":"invalid action"}')
        return True
    if data.get("confirm") != f"{action}:{name}":
        handler.send_bytes(400, "application/json; charset=utf-8", b'{"error":"confirmation mismatch"}')
        return True

    allowed = {
        "smb-manager.service", "smbd.service", "nmbd.service",
        "smb-disk-agent.service", "smbkdv-dashboard.service",
    }
    if name not in allowed:
        handler.send_bytes(403, "application/json; charset=utf-8", b'{"error":"service is not manageable"}')
        return True

    try:
        result = subprocess.run(
            ["/usr/bin/systemctl", action, name],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        handler.send_bytes(503, "application/json; charset=utf-8", b'{"error":"action execution failed"}')
        return True

    if result.returncode != 0:
        message = (result.stderr or result.stdout or "action failed")[-2000:]
        handler.send_bytes(409, "application/json; charset=utf-8", json.dumps({"error": message}).encode("utf-8"))
        return True

    handler.send_bytes(
        200, "application/json; charset=utf-8",
        json.dumps({"ok": True, "name": name, "action": action}).encode("utf-8"),
    )
    return True


def handle_power_action(handler: BaseHTTPRequestHandler) -> bool:
    """Run one of the two explicitly allowed host power actions."""
    if urlparse(handler.path).path != "/api/actions/power":
        return False

    expected = os.environ.get("ADMIN_TOKEN", "")
    supplied = handler.headers.get("X-Admin-Token", "")
    if not expected or not hmac.compare_digest(supplied, expected):
        handler.send_bytes(401, "application/json; charset=utf-8", b'{"error":"unauthorized"}')
        return True

    try:
        length = int(handler.headers.get("Content-Length", "0"))
        if length < 1 or length > 1024:
            raise ValueError("invalid body length")
        data = json.loads(handler.rfile.read(length))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError):
        handler.send_bytes(400, "application/json; charset=utf-8", b'{"error":"invalid JSON body"}')
        return True

    if not isinstance(data, dict) or set(data) != {"action", "confirm"}:
        handler.send_bytes(400, "application/json; charset=utf-8", b'{"error":"invalid request"}')
        return True

    commands = {
        "reboot": ["/usr/bin/systemctl", "reboot"],
        "poweroff": ["/usr/bin/systemctl", "poweroff"],
    }
    action = data.get("action")
    if not isinstance(action, str) or action not in commands:
        handler.send_bytes(400, "application/json; charset=utf-8", b'{"error":"invalid action"}')
        return True
    if data.get("confirm") != action:
        handler.send_bytes(400, "application/json; charset=utf-8", b'{"error":"confirmation mismatch"}')
        return True

    try:
        result = subprocess.run(
            commands[action],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=15, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        handler.send_bytes(503, "application/json; charset=utf-8", b'{"error":"power action execution failed"}')
        return True

    if result.returncode != 0:
        message = (result.stderr or result.stdout or "power action failed")[-2000:]
        handler.send_bytes(409, "application/json; charset=utf-8", json.dumps({"error": message}).encode("utf-8"))
        return True

    handler.send_bytes(
        202, "application/json; charset=utf-8",
        json.dumps({"ok": True, "action": action, "accepted": True}).encode("utf-8"),
    )
    return True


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

    def do_POST(self) -> None:
        if handle_login(self):
            return
        if handle_power_action(self):
            return
        if handle_system_action(self):
            return
        if handle_network_config_action(self):
            return
        if handle_updater_action(self):
            return
        if not proxy_smb_api(self, "POST"):
            self.send_bytes(404, "text/plain; charset=utf-8", b"not found\n")

    def do_PUT(self) -> None:
        if not proxy_smb_api(self, "PUT"):
            self.send_bytes(404, "text/plain; charset=utf-8", b"not found\n")

    def do_DELETE(self) -> None:
        if not proxy_smb_api(self, "DELETE"):
            self.send_bytes(404, "text/plain; charset=utf-8", b"not found\n")

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if serve_smb_asset(self, path):
            return
        if proxy_smb_api(self, "GET"):
            return
        if path == "/healthz":
            self.send_bytes(200, "text/plain; charset=utf-8", b"ok\n")
            return
        if path == "/":
            try:
                self.send_bytes(200, "text/html; charset=utf-8", dashboard_index_bytes())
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
    parser.add_argument("--port", type=int, default=80)
    args = parser.parse_args()
    if not os.environ.get("ADMIN_TOKEN"):
        raise SystemExit("ADMIN_TOKEN is required")
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"SMBKDV dashboard listening on {args.host}:{args.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
