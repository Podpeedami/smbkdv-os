#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)

VERSION_FILE="$ROOT_DIR/VERSION"
if [[ -L "$VERSION_FILE" || ! -f "$VERSION_FILE" ]]; then
  echo "ERROR: VERSION must be a regular, non-symlink file" >&2
  exit 1
fi
SMBKDV_VERSION=$(cat "$VERSION_FILE")
if [[ ! "$SMBKDV_VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "ERROR: VERSION must contain a strict semantic version (x.y.z)" >&2
  exit 1
fi

BUILD_DIR=${BUILD_DIR:-"$ROOT_DIR/.live-build-next"}
OUT_DIR=${OUT_DIR:-"$ROOT_DIR/dist-next"}
OFFLINE_PAYLOAD=${OFFLINE_PAYLOAD:-/tmp/smbkdv-offline-payload}
LIVE_BUILD_CACHE_DIR=${LIVE_BUILD_CACHE_DIR:-/opt/smbkdv-debian-cache/trixie-amd64}
REFRESH_APT_INDICES=${REFRESH_APT_INDICES:-0}
OTA_PUBLIC_KEY=${OTA_PUBLIC_KEY:-}

case "$REFRESH_APT_INDICES" in
  0|1) ;;
  *)
    echo "REFRESH_APT_INDICES must be 0 or 1." >&2
    exit 1
    ;;
esac

command -v lb >/dev/null 2>&1 || {
  echo "live-build is required (install the Debian live-build package)." >&2
  exit 1
}
command -v xorriso >/dev/null 2>&1 || {
  echo "xorriso is required." >&2
  exit 1
}
command -v python3 >/dev/null 2>&1 || {
  echo "python3 is required." >&2
  exit 1
}
command -v npm >/dev/null 2>&1 || {
  echo "npm is required to build the SMB Manager frontend." >&2
  exit 1
}

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Run this script as root (for example: sudo $0)." >&2
  exit 1
fi

if [[ -z "$OTA_PUBLIC_KEY" ]]; then
  echo "OTA_PUBLIC_KEY is required; refusing to build an ISO without OTA trust." >&2
  exit 1
fi
if [[ -L "$OTA_PUBLIC_KEY" || ! -f "$OTA_PUBLIC_KEY" ]]; then
  echo "OTA_PUBLIC_KEY must be a regular, non-symlink public key file." >&2
  exit 1
fi
OTA_KEY_INFO=$(openssl pkey -pubin -in "$OTA_PUBLIC_KEY" -text_pub -noout 2>/dev/null) || {
  echo "OTA_PUBLIC_KEY is not a valid PEM public key." >&2
  exit 1
}
if ! grep -q "ED25519 Public-Key:" <<<"$OTA_KEY_INFO"; then
  echo "OTA_PUBLIC_KEY must be an Ed25519 public key." >&2
  exit 1
fi
unset OTA_KEY_INFO


echo "==> Checking offline installation payload"
for required in \
  "$OFFLINE_PAYLOAD/smbkdv-bootstrap-trixie.tar" \
  "$OFFLINE_PAYLOAD/debian/Packages.gz" \
  "$OFFLINE_PAYLOAD/debian/Release"; do
  if [[ ! -s "$required" ]]; then
    echo "Required offline payload file is missing or empty: $required" >&2
    exit 1
  fi
done

DEB_COUNT=$(find "$OFFLINE_PAYLOAD/debian" -maxdepth 1 -type f -name '*.deb' | wc -l)
WHEEL_COUNT=$(find "$OFFLINE_PAYLOAD/python" -maxdepth 1 -type f -name '*.whl' | wc -l)
if [[ "$DEB_COUNT" -lt 1 || "$WHEEL_COUNT" -lt 1 ]]; then
  echo "Offline Debian repository or Python wheelhouse is empty." >&2
  exit 1
fi
echo "Offline payload OK: $DEB_COUNT Debian packages, $WHEEL_COUNT Python wheels"

mkdir -p "$OUT_DIR"
OUTPUT="$OUT_DIR/smbkdv-os-debian13-amd64.iso"
if [[ -e "$OUTPUT" || -L "$OUTPUT" ]]; then
  echo "Output ISO already exists; refusing to overwrite it: $OUTPUT" >&2
  exit 1
fi

if [[ -e "$BUILD_DIR" || -L "$BUILD_DIR" ]]; then
  if [[ ! -s "$BUILD_DIR/config/common" ]]; then
    echo "Existing build directory has no valid live-build configuration: $BUILD_DIR" >&2
    exit 1
  fi
  if ! grep -qx 'LB_MODE="debian"' "$BUILD_DIR/config/common"; then
    echo "Existing build directory is not configured for Debian mode: $BUILD_DIR" >&2
    exit 1
  fi
  echo "==> Reusing existing live-build directory: $BUILD_DIR"
else
  mkdir -p "$BUILD_DIR"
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
fi

cd "$BUILD_DIR"

echo "==> Configuring persistent Debian package cache"
python3 - "$BUILD_DIR/config/common" <<'PYCONFIG'
from pathlib import Path
import re
import sys

p = Path(sys.argv[1])
s = p.read_text(encoding="utf-8")

settings = {
    "LB_CACHE_INDICES": "true",
    "LB_CACHE_PACKAGES": "true",
    "LB_CACHE_STAGES": "bootstrap",
}

for key, value in settings.items():
    pattern = re.compile(rf'^{key}="[^"]*"$', re.MULTILINE)
    s, count = pattern.subn(f'{key}="{value}"', s)
    if count != 1:
        raise SystemExit(f"Expected exactly one {key} setting, found {count}")

p.write_text(s, encoding="utf-8")
PYCONFIG

mkdir -p cache "$LIVE_BUILD_CACHE_DIR"

for name in bootstrap packages.bootstrap packages.chroot packages.binary indices.bootstrap; do
  if [[ -d "$LIVE_BUILD_CACHE_DIR/$name" ]]; then
    cp -a "$LIVE_BUILD_CACHE_DIR/$name" cache/
    echo "Restored cache: $name"
  fi
done

if [[ "$REFRESH_APT_INDICES" == "1" ]]; then
  echo "==> Forced APT index refresh requested"
  rm -rf cache/indices.bootstrap
fi

sync_cache_component() {
  local name="$1"
  local source="$BUILD_DIR/cache/$name"
  local target="$LIVE_BUILD_CACHE_DIR/$name"
  local temp backup

  [[ -d "$source" ]] || return 0

  # Package archives are merged to retain useful older versions.
  if [[ "$name" == packages.* ]]; then
    mkdir -p "$target"
    cp -a "$source/." "$target/"
    return
  fi

  # Bootstrap and APT indices are complete snapshots.
  temp=$(mktemp -d "$LIVE_BUILD_CACHE_DIR/.${name}.sync.XXXXXX")
  backup="$LIVE_BUILD_CACHE_DIR/.${name}.previous.$$"

  if ! cp -a "$source/." "$temp/"; then
    rm -rf "$temp"
    return 1
  fi

  if [[ -e "$target" ]]; then
    if ! mv "$target" "$backup"; then
      rm -rf "$temp"
      return 1
    fi
  fi

  if mv "$temp" "$target"; then
    rm -rf "$backup"
  else
    if [[ -e "$backup" ]]; then
      mv "$backup" "$target" || true
    fi
    rm -rf "$temp"
    return 1
  fi
}

cache_sync_on_exit() {
  local status=$?
  local name

  trap - EXIT
  mkdir -p "$LIVE_BUILD_CACHE_DIR"

  for name in bootstrap packages.bootstrap packages.chroot packages.binary indices.bootstrap; do
    if ! sync_cache_component "$name"; then
      echo "WARNING: failed to synchronize cache component: $name" >&2
      [[ "$status" -ne 0 ]] || status=1
    fi
  done

  echo "==> Persistent Debian cache synchronized"
  exit "$status"
}
trap cache_sync_on_exit EXIT

echo "==> Persistent cache: $LIVE_BUILD_CACHE_DIR"

echo "==> Adding SMBKDV graphical installer"
mkdir -p config/package-lists config/includes.chroot/opt/smbkdv-installer/backend config/includes.chroot/opt/smbkdv-installer/provisioning/web config/includes.chroot/usr/local/lib/smbkdv-installer config/includes.chroot/etc/systemd/system/multi-user.target.wants config/includes.chroot/etc/systemd/system/graphical.target.wants
cp "$ROOT_DIR/installer/live-build/package-lists/smbkdv.list.chroot" config/package-lists/
cp -a "$ROOT_DIR/installer/gui/." config/includes.chroot/opt/smbkdv-installer/
install -D -m 0644 "$ROOT_DIR/branding/logo-glossy.png" config/includes.chroot/opt/smbkdv-installer/logo-glossy.png
install -D -m 0644 "$ROOT_DIR/branding/logo-home-server.png" config/includes.chroot/usr/share/backgrounds/smbkdv-os/wallpaper.png
install -D -m 0755 "$ROOT_DIR/installer/live-build/includes.chroot/etc/xdg/openbox/autostart" config/includes.chroot/etc/xdg/openbox/autostart
mkdir -p config/includes.chroot/opt/smbkdv-installer/provisioning/offline
cp -a "$OFFLINE_PAYLOAD/smbkdv-bootstrap-trixie.tar" \
  config/includes.chroot/opt/smbkdv-installer/provisioning/offline/
cp -a "$OFFLINE_PAYLOAD/debian" \
  config/includes.chroot/opt/smbkdv-installer/provisioning/offline/
cp -a "$OFFLINE_PAYLOAD/python" \
  config/includes.chroot/opt/smbkdv-installer/provisioning/offline/
tar --exclude="smb-manager/frontend/node_modules" \
  --exclude="smb-manager/frontend/dist" \
  --exclude="*/__pycache__" \
  --exclude="__pycache__" \
  --exclude="*.pyc" \
  -czf config/includes.chroot/opt/smbkdv-installer/provisioning/smb-manager-source.tar.gz \
  -C "$ROOT_DIR/vendor" smb-manager
python3 "$ROOT_DIR/installer/build-smb-frontend.py" \
  --output "$BUILD_DIR/config/includes.chroot/opt/smbkdv-installer/provisioning/smb-manager-frontend.tar.gz"
cp "$ROOT_DIR/systemd/smbkdv-dashboard.service" config/includes.chroot/opt/smbkdv-installer/provisioning/
cp "$ROOT_DIR/systemd/smbkdv-updater.service" config/includes.chroot/opt/smbkdv-installer/provisioning/
cp "$ROOT_DIR/systemd/smbkdv-updater-recovery.service" config/includes.chroot/opt/smbkdv-installer/provisioning/
cp "$ROOT_DIR/systemd/smbkdv-updater-self-update.service" config/includes.chroot/opt/smbkdv-installer/provisioning/
install -D -m 0644 "$VERSION_FILE" \
  config/includes.chroot/opt/smbkdv-installer/provisioning/version
UPDATER_STAGING=config/includes.chroot/opt/smbkdv-installer/provisioning/updater
rm -rf "$UPDATER_STAGING"
mkdir -p "$UPDATER_STAGING"
for name in __init__.py updater.py apply.py daemon.py self_update_helper.py; do
  install -m 0644 "$ROOT_DIR/updater/$name" \
    "config/includes.chroot/opt/smbkdv-installer/provisioning/updater/$name"
done
OTA_KEY_DEST=config/includes.chroot/opt/smbkdv-installer/provisioning/ota-public.pem
rm -f "$OTA_KEY_DEST"
install -D -m 0644 "$OTA_PUBLIC_KEY" "$OTA_KEY_DEST"
echo "==> Embedded trusted OTA Ed25519 public key"
cp "$ROOT_DIR/systemd/smb-network-agent.service" config/includes.chroot/opt/smbkdv-installer/provisioning/
install -D -m 0755 "$ROOT_DIR/network-agent/agent.py" config/includes.chroot/opt/smbkdv-installer/provisioning/network-agent/agent.py
install -D -m 0755 "$ROOT_DIR/network-config-agent/agent.py" config/includes.chroot/opt/smbkdv-installer/provisioning/network-config-agent/agent.py
install -D -m 0644 "$ROOT_DIR/network-config-agent/config.py" config/includes.chroot/opt/smbkdv-installer/provisioning/network-config-agent/config.py
install -D -m 0644 "$ROOT_DIR/network-config-agent/transaction.py" config/includes.chroot/opt/smbkdv-installer/provisioning/network-config-agent/transaction.py
install -D -m 0755 "$ROOT_DIR/network-config-agent/rollback.py" config/includes.chroot/opt/smbkdv-installer/provisioning/network-config-agent/rollback.py
cp "$ROOT_DIR/systemd/smb-network-config-agent.service" "$ROOT_DIR/systemd/smb-network-config-rollback.service" "$ROOT_DIR/systemd/smb-network-config-rollback.timer" config/includes.chroot/opt/smbkdv-installer/provisioning/
cp -a "$ROOT_DIR/web/." config/includes.chroot/opt/smbkdv-installer/provisioning/web/
cp -a "$ROOT_DIR/installer/backend/install_plan.py" "$ROOT_DIR/installer/backend/network_discovery.py" config/includes.chroot/opt/smbkdv-installer/backend/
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

install -m 0644 "$ISO" "$OUTPUT"
echo "==> SMBKDV live ISO created"
sha256sum "$OUTPUT"
ls -lh "$OUTPUT"
