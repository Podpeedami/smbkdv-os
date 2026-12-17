#!/usr/bin/env python3
"""Validation and rendering for SMBKDV OS network configuration."""
import ipaddress
import re


def validate_config(data):
    if not isinstance(data, dict):
        raise ValueError("Configuration must be an object")

    allowed = {"interface", "mode", "address", "gateway", "dns"}
    if set(data) - allowed:
        raise ValueError("Unknown network configuration field")

    interface = data.get("interface")
    mode = data.get("mode")

    if not isinstance(interface, str) or not re.fullmatch(
        r"[A-Za-z0-9_.-]{1,15}", interface
    ) or interface in {".", ".."}:
        raise ValueError("Invalid network interface")

    if mode not in {"dhcp", "static"}:
        raise ValueError("Invalid network mode")

    if mode == "dhcp":
        return {
            "interface": interface,
            "mode": "dhcp",
            "address": "",
            "gateway": "",
            "dns": [],
        }

    try:
        address = ipaddress.IPv4Interface(data.get("address", ""))
        gateway = ipaddress.IPv4Address(data.get("gateway", ""))
    except (ValueError, TypeError):
        raise ValueError("Invalid IPv4 address or gateway") from None

    if gateway not in address.network:
        raise ValueError("Gateway must be inside the configured subnet")

    raw_dns = data.get("dns")
    if not isinstance(raw_dns, list) or not raw_dns:
        raise ValueError("At least one DNS server is required")

    dns = []
    for value in raw_dns:
        try:
            dns.append(str(ipaddress.IPv4Address(value)))
        except (ValueError, TypeError):
            raise ValueError("Invalid DNS server") from None

    if len(dns) > 4 or len(set(dns)) != len(dns):
        raise ValueError("DNS list must contain 1 to 4 unique servers")

    return {
        "interface": interface,
        "mode": "static",
        "address": str(address),
        "gateway": str(gateway),
        "dns": dns,
    }


def render_network_file(data):
    config = validate_config(data)
    lines = [
        "[Match]",
        f"Name={config['interface']}",
        "",
        "[Network]",
    ]

    if config["mode"] == "dhcp":
        lines.append("DHCP=yes")
    else:
        lines.append(f"Address={config['address']}")
        lines.append(f"Gateway={config['gateway']}")
        lines.extend(f"DNS={server}" for server in config["dns"])

    return "\n".join(lines) + "\n"
