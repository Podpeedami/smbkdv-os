#!/usr/bin/env python3
"""Physical Ethernet interface discovery for the graphical installer."""

import re
from pathlib import Path


def discover_network_interfaces(root=Path("/sys/class/net")) -> list[str]:
    """Return physical Ethernet interfaces, excluding Wi-Fi and virtual links."""
    if not root.is_dir():
        return []

    result = []
    for item in sorted(root.iterdir(), key=lambda path: path.name):
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,15}", item.name):
            continue
        if item.name in {".", ".."}:
            continue

        interface = root / item.name
        try:
            if not (interface / "device").exists():
                continue
            if (interface / "wireless").exists():
                continue
            if (interface / "type").read_text(encoding="ascii").strip() != "1":
                continue
        except (OSError, UnicodeError):
            continue

        result.append(item.name)

    return result
