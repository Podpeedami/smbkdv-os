#!/usr/bin/env python3
"""Independent systemd-triggered network rollback."""
import subprocess
import sys

from transaction import NetworkTransaction


def rollback_network(manager=None, run=None):
    manager = manager or NetworkTransaction()
    run = run or subprocess.run

    try:
        restored = manager.restore_pending()
        if not restored:
            return 0
    except Exception as exc:
        print(f"Network rollback failed: {exc}", file=sys.stderr)
        return 1

    for service in ("systemd-networkd.service", "systemd-resolved.service"):
        try:
            result = run(
                ["/usr/bin/systemctl", "restart", service],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"Could not restart {service}: {exc}", file=sys.stderr)
            return 1

        if result.returncode != 0:
            print(f"Could not restart {service}: {result.stderr}", file=sys.stderr)
            return 1

    try:
        manager.finish_rollback()
    except Exception as exc:
        print(f"Could not finalize network rollback: {exc}", file=sys.stderr)
        return 1

    print("Previous network configuration restored.")
    return 0


if __name__ == "__main__":
    raise SystemExit(rollback_network())
