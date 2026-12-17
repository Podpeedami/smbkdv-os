#!/usr/bin/env python3
"""Non-executing contract for a future staged Debian installer.

This module deliberately has no subprocess, filesystem, mount, or block-device
operations. A future executor must supply its own narrowly allowlisted stage
runner and an independent root-side disk revalidation callback.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Final

from disk_guard import DiskIdentity


class InstallAuthorizationError(RuntimeError):
    """Raised when the operator has not explicitly approved disk erasure."""


class InstallIdentityChanged(RuntimeError):
    """Raised when the selected disk no longer matches its reviewed identity."""


# Every stage, including mount/configuration stages, revalidates the target.
# The list is an ordered contract, not a list of shell commands.
INSTALL_STAGES: Final[tuple[str, ...]] = (
    "partition_table",
    "create_filesystems",
    "mount_target",
    "bootstrap_debian",
    "configure_system",
    "install_bootloader",
)


def run_staged_contract(
    expected: DiskIdentity,
    *,
    confirmed: bool,
    revalidate: Callable[[], DiskIdentity],
    stage_runner: Callable[[str, DiskIdentity], None],
) -> tuple[str, ...]:
    """Drive a mocked/injected stage runner with a fresh identity check per stage.

    No default runner is provided. This function cannot perform installation
    by itself; callers must explicitly confirm and inject both callbacks.
    """
    if confirmed is not True:
        raise InstallAuthorizationError(
            "explicit destructive-install confirmation is required"
        )
    if not callable(revalidate) or not callable(stage_runner):
        raise TypeError("revalidation and stage runner callbacks are required")

    completed: list[str] = []
    for stage in INSTALL_STAGES:
        current = revalidate()
        if not isinstance(current, DiskIdentity) or current != expected:
            raise InstallIdentityChanged(
                f"disk identity changed before stage: {stage}"
            )
        # The runner receives a typed stage name and the already-reviewed
        # identity, never a client-supplied command or shell string.
        stage_runner(stage, expected)
        completed.append(stage)

    return tuple(completed)
