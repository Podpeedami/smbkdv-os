#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
BUILD_DIR=${BUILD_DIR:-"$ROOT_DIR/.live-build"}
OUT_DIR=${OUT_DIR:-"$ROOT_DIR/dist"}

command -v lb >/dev/null 2>&1 || {
  echo "live-build is required (install the Debian live-build package)." >&2
  exit 1
}
command -v xorriso >/dev/null 2>&1 || {
  echo "xorriso is required." >&2
  exit 1
}

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Run this script as root (for example: sudo $0)." >&2
  exit 1
fi

rm -rf "$BUILD_DIR"
mkdir -p "$BUILD_DIR" "$OUT_DIR"
cd "$BUILD_DIR"

echo "==> Configuring Debian 13 live system"
lb config \
  --mode debian \
  --distribution trixie \
  --architectures amd64 \
  --binary-images iso-hybrid \
  --archive-areas "main contrib non-free-firmware" \
  --mirror-bootstrap "http://deb.debian.org/debian" \
  --mirror-chroot "http://deb.debian.org/debian" \
  --mirror-chroot-security "http://security.debian.org/debian-security" \
  --mirror-binary "http://deb.debian.org/debian" \
  --mirror-binary-security "http://security.debian.org/debian-security" \
  --keyring-packages debian-archive-keyring \
  --bootappend-live "boot=live components username=smbkdv hostname=smbkdv" \
  --debian-installer false

echo "==> Adding SMBKDV graphical installer"
mkdir -p config/package-lists config/includes.chroot/opt/smbkdv-installer/backend config/includes.chroot/opt/smbkdv-installer/provisioning/web config/includes.chroot/usr/local/lib/smbkdv-installer config/includes.chroot/etc/systemd/system/multi-user.target.wants config/includes.chroot/etc/systemd/system/graphical.target.wants
cp "$ROOT_DIR/installer/live-build/package-lists/smbkdv.list.chroot" config/package-lists/
cp -a "$ROOT_DIR/installer/gui/." config/includes.chroot/opt/smbkdv-installer/
SMB_MANAGER_REF=c987bddefe235852df768995b024d2b6eddbc4d9
curl -fsSL "https://codeload.github.com/Podpeedami/smb-managerKDV/tar.gz/$SMB_MANAGER_REF" \
  -o config/includes.chroot/opt/smbkdv-installer/provisioning/smb-manager-source.tar.gz
cp "$ROOT_DIR/systemd/smbkdv-dashboard.service" config/includes.chroot/opt/smbkdv-installer/provisioning/
cp -a "$ROOT_DIR/web/." config/includes.chroot/opt/smbkdv-installer/provisioning/web/
cp -a "$ROOT_DIR/installer/backend/install_plan.py" config/includes.chroot/opt/smbkdv-installer/backend/
cp -a "$ROOT_DIR/installer/backend/disk_guard.py" "$ROOT_DIR/installer/backend/installer_service.py" "$ROOT_DIR/installer/backend/disk_operations.py" "$ROOT_DIR/installer/backend/debian_bootstrap.py" "$ROOT_DIR/installer/backend/native_provision.py" "$ROOT_DIR/installer/backend/installer_executor.py" config/includes.chroot/usr/local/lib/smbkdv-installer/
ln -sfn ../smbkdv-installer-preflight.service config/includes.chroot/etc/systemd/system/multi-user.target.wants/smbkdv-installer-preflight.service
ln -sfn ../smbkdv-installer-install.service config/includes.chroot/etc/systemd/system/multi-user.target.wants/smbkdv-installer-install.service
# Force the Live image into a graphical boot and explicitly start LightDM.
ln -sfn /lib/systemd/system/graphical.target config/includes.chroot/etc/systemd/system/default.target
ln -sfn /lib/systemd/system/lightdm.service config/includes.chroot/etc/systemd/system/display-manager.service
ln -sfn /lib/systemd/system/lightdm.service config/includes.chroot/etc/systemd/system/graphical.target.wants/lightdm.service
cp -a "$ROOT_DIR/installer/live-build/includes.chroot/." config/includes.chroot/
chmod 0755 config/includes.chroot/usr/local/bin/smbkdv-installer

echo "==> Building live ISO"
lb build

echo "==> Verifying required partitioning tools in the Live filesystem"
if [[ ! -x "$BUILD_DIR/chroot/usr/sbin/partprobe" && ! -x "$BUILD_DIR/chroot/sbin/partprobe" ]]; then
  echo "partprobe is missing from the Live filesystem; ensure the parted package is included." >&2
  exit 1
fi
if [[ ! -x "$BUILD_DIR/chroot/usr/sbin/sfdisk" && ! -x "$BUILD_DIR/chroot/sbin/sfdisk" ]]; then
  echo "sfdisk is missing from the Live filesystem; ensure util-linux is included." >&2
  exit 1
fi

ISO="$BUILD_DIR/live-image-amd64.hybrid.iso"
if [[ ! -s "$ISO" ]]; then
  echo "Expected live-build output was not created: $ISO" >&2
  find "$BUILD_DIR" -maxdepth 2 -type f -name '*.iso' -print >&2
  exit 1
fi

OUTPUT="$OUT_DIR/smbkdv-os-debian13-amd64.iso"
install -m 0644 "$ISO" "$OUTPUT"
echo "==> SMBKDV live ISO created"
sha256sum "$OUTPUT"
ls -lh "$OUTPUT"
