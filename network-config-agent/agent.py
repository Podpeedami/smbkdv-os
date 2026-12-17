#!/usr/bin/env python3
"""Restricted network configuration agent."""
import json
import os
from pathlib import Path
import re
import socket
import socketserver
import stat
import subprocess
from http.server import BaseHTTPRequestHandler

from config import validate_config
from transaction import NetworkTransaction

SOCKET_DIR = "/run/smb-network-config-agent"
SOCKET_PATH = os.path.join(SOCKET_DIR, "agent.sock")
TIMER = "smb-network-config-rollback.timer"


def systemctl(action, unit=TIMER):
    """Run only explicitly allowed systemd operations."""
    if action not in {"start", "stop", "restart"}:
        raise ValueError("Unsupported service action")

    if unit == TIMER:
        pass
    elif unit in {
        "systemd-networkd.service",
        "systemd-resolved.service",
    }:
        if action != "restart":
            raise ValueError("Only restart is allowed for network services")
    else:
        raise ValueError("Unsupported systemd unit")

    result = subprocess.run(
        ["/usr/bin/systemctl", action, unit],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "systemctl failed")


def restore_network(manager, transaction_id, run_systemctl, run_networkctl):
    """Restore the previous file and activate it before clearing state."""
    restored = manager.restore_pending(transaction_id)
    if not restored:
        return False

    run_networkctl("reload")
    run_systemctl("restart", "systemd-networkd.service")
    run_systemctl("restart", "systemd-resolved.service")
    manager.finish_rollback(transaction_id)
    return True


def networkctl(*arguments, run=None):
    """Run only explicitly allowed networkctl operations."""
    if not arguments or arguments[0] not in {"reload", "reconfigure"}:
        raise ValueError("Unsupported networkctl operation")

    if arguments[0] == "reload" and len(arguments) != 1:
        raise ValueError("Invalid networkctl reload arguments")

    if arguments[0] == "reconfigure":
        if (
            len(arguments) != 2
            or not isinstance(arguments[1], str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,15}", arguments[1])
            or arguments[1] in {".", ".."}
        ):
            raise ValueError("Invalid network interface")

    runner = run or subprocess.run
    result = runner(
        ["/usr/bin/networkctl", *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "networkctl failed")


def is_physical_ethernet(name):
    """Accept only physical Ethernet interfaces exposed by sysfs."""
    if not isinstance(name, str) or not re.fullmatch(
        r"[A-Za-z0-9_.-]{1,15}", name
    ) or name in {".", ".."}:
        return False

    interface = Path("/sys/class/net") / name
    try:
        if not (interface / "device").exists():
            return False
        if (interface / "wireless").exists():
            return False
        return (interface / "type").read_text(
            encoding="ascii"
        ).strip() == "1"
    except (OSError, UnicodeError):
        return False


def apply_config(data, manager=None, run_systemctl=None, run_networkctl=None):
    manager = manager or NetworkTransaction()
    run_systemctl = run_systemctl or systemctl
    run_networkctl = run_networkctl or networkctl

    if not isinstance(data, dict):
        raise ValueError("Request must be an object")

    # The browser may supply an ID before applying network changes.
    supplied_id = data.get("transaction_id")
    if supplied_id is not None and (
        not isinstance(supplied_id, str)
        or not re.fullmatch(r"[0-9a-f]{32}", supplied_id)
    ):
        raise ValueError("Invalid transaction ID")

    # Validate only network fields; transaction metadata is not configuration.
    config_data = {key: value for key, value in data.items()
                   if key != "transaction_id"}
    config = validate_config(config_data)
    if not is_physical_ethernet(config["interface"]):
        raise ValueError("Selected interface is not a physical Ethernet device")

    # Start the timer before changing the configuration file.
    run_systemctl("restart")

    try:
        if supplied_id is None:
            transaction_id = manager.begin(config)
        else:
            transaction_id = manager.begin(
                config, transaction_id=supplied_id
            )
    except Exception:
        # begin() can fail after persisting pending state.
        try:
            pending = manager._read_state()
        except Exception:
            pending = True

        if pending is None:
            try:
                run_systemctl("stop")
            except Exception:
                pass
        raise

    try:
        run_networkctl("reload")
        run_networkctl("reconfigure", config["interface"])
    except Exception:
        # Restore and re-apply the previous configuration.
        # Keep pending state if restoration or reconfiguration fails;
        # the independent timer can retry it.
        try:
            if restore_network(
                manager, transaction_id, run_systemctl, run_networkctl
            ):
                run_systemctl("stop")
        except Exception:
            # Preserve pending state so the independent timer can retry.
            pass
        raise

    return {"transaction_id": transaction_id, "status": "pending"}


def confirm_config(data, manager=None, run_systemctl=None):
    manager = manager or NetworkTransaction()
    run_systemctl = run_systemctl or systemctl

    if not isinstance(data, dict):
        raise ValueError("Request must be an object")

    transaction_id = data.get("transaction_id")
    if not isinstance(transaction_id, str) or not re.fullmatch(
        r"[0-9a-f]{32}", transaction_id
    ):
        raise ValueError("Invalid transaction ID")

    manager.confirm(transaction_id)

    try:
        run_systemctl("stop")
    except Exception:
        # The timer may still fire, but with no pending transaction it is safe.
        raise

    return {"status": "confirmed"}


def rollback_config(
    manager=None, run_systemctl=None, run_networkctl=None
):
    manager = manager or NetworkTransaction()
    run_systemctl = run_systemctl or systemctl
    run_networkctl = run_networkctl or networkctl

    state = manager._read_state()
    if state is None:
        return {"status": "no_pending_transaction"}

    transaction_id = state["id"]
    if not restore_network(
        manager, transaction_id, run_systemctl, run_networkctl
    ):
        return {"status": "no_pending_transaction"}

    run_systemctl("stop")
    return {"status": "rolled_back"}


class Handler(BaseHTTPRequestHandler):
    server_version = "SMBNetworkConfigAgent/1.0"
    protocol_version = "HTTP/1.0"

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

    def read_json(self):
        raw_length = self.headers.get("Content-Length", "")
        if not raw_length.isdigit():
            raise ValueError("Invalid Content-Length")
        length = int(raw_length)
        if length < 1 or length > 8192:
            raise ValueError("Request body size is invalid")
        value = json.loads(self.rfile.read(length).decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("Request must be an object")
        return value

    def do_POST(self):
        if self.path not in {
            "/v1/apply",
            "/v1/confirm",
            "/v1/rollback",
        }:
            self.send_json(404, {"error": "not_found"})
            return

        try:
            data = self.read_json()

            if self.path == "/v1/apply":
                result = apply_config(data)
            elif self.path == "/v1/confirm":
                result = confirm_config(data)
            else:
                result = rollback_config()

            self.send_json(200, result)

        except (ValueError, json.JSONDecodeError) as exc:
            self.send_json(400, {"error": str(exc)})
        except RuntimeError as exc:
            self.send_json(409, {"error": str(exc)})
        except Exception:
            self.send_json(500, {"error": "operation_failed"})

    def do_GET(self):
        self.send_json(405, {"error": "method_not_allowed"})

    def do_PUT(self):
        self.send_json(405, {"error": "method_not_allowed"})

    def do_DELETE(self):
        self.send_json(405, {"error": "method_not_allowed"})

    def log_message(self, fmt, *args):
        pass


class ThreadingUnixServer(
    socketserver.ThreadingMixIn, socketserver.UnixStreamServer
):
    daemon_threads = True
    allow_reuse_address = True


def main():
    if os.geteuid() != 0:
        raise RuntimeError("Network configuration agent must run as root")

    os.makedirs(SOCKET_DIR, mode=0o700, exist_ok=True)
    info = os.lstat(SOCKET_DIR)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0:
        raise RuntimeError("Socket directory must be a root-owned directory")

    os.chmod(SOCKET_DIR, 0o700)

    try:
        info = os.lstat(SOCKET_PATH)
        if not stat.S_ISSOCK(info.st_mode):
            raise RuntimeError("Refusing to replace non-socket path")
        if info.st_uid != 0:
            raise RuntimeError("Refusing to replace non-root-owned socket")
        os.unlink(SOCKET_PATH)
    except FileNotFoundError:
        pass

    with ThreadingUnixServer(SOCKET_PATH, Handler) as server:
        os.chmod(SOCKET_PATH, 0o600)
        os.chown(SOCKET_PATH, 0, 0)
        server.serve_forever()


if __name__ == "__main__":
    main()
