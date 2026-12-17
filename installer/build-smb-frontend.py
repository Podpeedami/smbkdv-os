#!/usr/bin/env python3
"""Build the patched SMB Manager frontend for inclusion in the installation ISO."""

import argparse
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "installer" / "backend"))

from native_provision import _patch_smb_frontend


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()

    source = ROOT / "vendor/smb-manager/frontend"
    package = source / "package.json"
    lock = source / "package-lock.json"

    if not package.is_file() or not lock.is_file():
        raise SystemExit("Frontend package.json or package-lock.json is missing")

    args.output = args.output.resolve()
    args.output.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="smbkdv-frontend-build-") as temp:
        work = Path(temp) / "frontend"
        shutil.copytree(
            source,
            work,
            ignore=shutil.ignore_patterns(
                "node_modules", "dist", "__pycache__", "*.pyc", "*.pyo"
            ),
        )

        print("==> Applying SMBKDV frontend patches", flush=True)
        _patch_smb_frontend(work)

        print("==> Installing locked frontend dependencies", flush=True)
        subprocess.run(
            ["npm", "ci", "--offline", "--no-audit", "--no-fund"],
            cwd=work,
            check=True,
        )

        print("==> Building frontend", flush=True)
        subprocess.run(
            ["npm", "run", "build", "--", "--base=/smb-manager/"],
            cwd=work,
            check=True,
        )

        dist = work / "dist"
        assets = dist / "assets"
        index = dist / "index.html"

        js = list(assets.glob("*.js")) if assets.is_dir() else []
        css = list(assets.glob("*.css")) if assets.is_dir() else []

        if not index.is_file() or len(js) != 1 or len(css) != 1:
            raise SystemExit(
                "Invalid frontend build: expected index.html, one JS bundle and one CSS bundle"
            )

        print(f"==> Packaging {js[0].name} and {css[0].name}", flush=True)

        with tarfile.open(args.output, "w:gz") as archive:
            archive.add(index, arcname="index.html")
            archive.add(assets, arcname="assets")

    print(f"Frontend archive created: {args.output}")
    print(f"Archive size: {args.output.stat().st_size} bytes")


if __name__ == "__main__":
    main()
