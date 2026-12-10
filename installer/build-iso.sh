#!/usr/bin/env bash
set -Eeuo pipefail

ROOT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
WORK_DIR=${WORK_DIR:-"$ROOT_DIR/.work"}
OUT_DIR=${OUT_DIR:-"$ROOT_DIR/dist"}
BASE_URL=https://cdimage.debian.org/debian-cd/current/amd64/iso-cd
ISO_NAME=$(curl -fsSL "$BASE_URL/" | grep -oE 'debian-[0-9.]+-amd64-netinst\.iso' | sort -Vu | tail -n1)
if [[ -z "$ISO_NAME" ]]; then
  echo "Could not discover the current Debian amd64 netinst ISO." >&2
  exit 1
fi

mkdir -p "$WORK_DIR" "$OUT_DIR"
cd "$WORK_DIR"
echo "==> Downloading $ISO_NAME"
curl -fL --retry 3 "$BASE_URL/$ISO_NAME" -o debian-netinst.iso
curl -fL --retry 3 "$BASE_URL/SHA512SUMS" -o SHA512SUMS
# Match the exact filename as data (not as a regular expression), then
# rewrite only the local filename consumed by sha512sum -c.
if ! awk -v iso="$ISO_NAME" '
  $NF == iso && length($1) == 128 && $1 ~ /^[[:xdigit:]]+$/ {
    print $1 "  debian-netinst.iso"
    matches++
  }
  END { if (matches != 1) exit 1 }
' SHA512SUMS > expected.sha512; then
  echo "Could not find exactly one valid SHA512 entry for $ISO_NAME." >&2
  exit 1
fi
sha512sum --check expected.sha512

echo "==> Extracting ISO"
rm -rf iso-root
mkdir iso-root
xorriso -osirrox on -indev debian-netinst.iso -extract / iso-root >/dev/null 2>&1
# Debian ISO files retain read-only permissions; sed -i needs writable parent dirs/files.
chmod u+w iso-root/isolinux iso-root/boot/grub iso-root/isolinux/txt.cfg iso-root/boot/grub/grub.cfg

echo "==> Injecting SMBKDV installer payload"
mkdir -p iso-root/smbkdv
cp "$ROOT_DIR/installer/preseed.cfg" iso-root/smbkdv/preseed.cfg
cp "$ROOT_DIR/scripts/install-smbkdv.sh" iso-root/smbkdv/install-smbkdv.sh
cp "$ROOT_DIR/systemd/smbkdv-firstboot.service" iso-root/smbkdv/smbkdv-firstboot.service

# Keep Debian's original bootloader entries and add unattended preseed parameters.
if [[ -f iso-root/isolinux/txt.cfg ]]; then
  sed -i '/^[[:space:]]*append[[:space:]]/ s|$| auto=true priority=critical preseed/file=/cdrom/smbkdv/preseed.cfg|' iso-root/isolinux/txt.cfg
else
  echo "Expected isolinux/txt.cfg was not found in Debian ISO." >&2
  exit 1
fi
if [[ -f iso-root/boot/grub/grub.cfg ]]; then
  sed -i '/^[[:space:]]*linux[[:space:]]/ s|$| auto=true priority=critical preseed/file=/cdrom/smbkdv/preseed.cfg|' iso-root/boot/grub/grub.cfg
else
  echo "Expected boot/grub/grub.cfg was not found in Debian ISO." >&2
  exit 1
fi

OUTPUT="$OUT_DIR/smbkdv-os-debian13-amd64.iso"
echo "==> Rebuilding hybrid BIOS/UEFI ISO"
xorriso -indev debian-netinst.iso -outdev "$OUTPUT" \
  -map iso-root/smbkdv /smbkdv \
  -map iso-root/isolinux/txt.cfg /isolinux/txt.cfg \
  -map iso-root/boot/grub/grub.cfg /boot/grub/grub.cfg \
  -boot_image any replay >/dev/null

echo "==> ISO created"
sha256sum "$OUTPUT"
ls -lh "$OUTPUT"
