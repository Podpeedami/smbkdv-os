#!/usr/bin/env bash
set -Eeuo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Run this installer as root." >&2
  exit 1
fi

export DEBIAN_FRONTEND=noninteractive
APP_DIR=/opt/smbkdv

echo "==> Installing Debian dependencies"
apt-get update
apt-get install -y ca-certificates curl gnupg openssl python3 iproute2 util-linux gdisk parted e2fsprogs

echo "==> Installing Docker Engine and Compose from Debian packages"
# Prefer Debian's docker.io stack. It is the tested configuration on Debian 13
# and avoids mixing docker.io/containerd with Docker CE's containerd.io package.
if ! command -v docker >/dev/null 2>&1; then
  apt-get install -y docker.io docker-compose
elif ! docker compose version >/dev/null 2>&1; then
  apt-get install -y docker-compose
fi
command -v docker >/dev/null 2>&1
docker compose version
systemctl enable --now docker

echo "==> Creating persistent directories"
install -d -m 0755 /mnt/samba /mnt/smb-manager "$APP_DIR"/{samba,samba-lib,state} "$AGENT_DIR"

echo "==> Creating application environment"
if [[ ! -s "$APP_DIR/.env" ]]; then
  ADMIN_TOKEN=$(openssl rand -hex 32)
  SMB_SERVER_NAME=$(hostname -s | tr '[:lower:]' '[:upper:]')
  umask 077
  cat > "$APP_DIR/.env" <<EOF
ADMIN_TOKEN=$ADMIN_TOKEN
SMB_SERVER_NAME=$SMB_SERVER_NAME
WEB_PORT=8082
EOF
fi
chmod 0600 "$APP_DIR/.env"

echo "==> Installing native SMB Manager systemd service"
SMB_MANAGER_REF=4ee7c8072f14eb19f24106e2fe35717f1757fadd
NATIVE_SRC=$(mktemp -d)
trap 'rm -rf "$NATIVE_SRC"' EXIT
curl -fsSL "https://codeload.github.com/Podpeedami/smb-managerKDV/tar.gz/$SMB_MANAGER_REF" \
  | tar -xz --strip-components=1 -C "$NATIVE_SRC"
bash "$NATIVE_SRC/scripts/install-native.sh"

echo "==> Installing SMBKDV OS web dashboard"
install -d -m 0755 /opt/smbkdv-dashboard
cp -a /opt/smbkdv-os/web/. /opt/smbkdv-dashboard/
chown -R root:root /opt/smbkdv-dashboard
chmod 0755 /opt/smbkdv-dashboard/server.py
install -m 0644 /opt/smbkdv-os/smbkdv-dashboard.service /etc/systemd/system/smbkdv-dashboard.service
systemctl daemon-reload
systemctl enable --now smbkdv-dashboard.service
for attempt in $(seq 1 15); do
  if curl -fsS http://127.0.0.1:8080/healthz >/dev/null; then
    break
  fi
  sleep 2
done
curl -fsS http://127.0.0.1:8080/healthz >/dev/null

install -d -m 0755 /var/lib/smbkdv-os
printf 'provisioned_at=%s\n' "$(date --iso-8601=seconds)" > /var/lib/smbkdv-os/provisioned
chmod 0600 /var/lib/smbkdv-os/provisioned

echo
echo "SMBKDV OS setup completed."
echo "Web interface: http://$(hostname -I | awk '{print $1}'):8082"
SERVER_IP=$(hostname -I)
SERVER_IP=${SERVER_IP%% *}
echo "SMBKDV OS dashboard: http://${SERVER_IP}:8080"
echo "Admin token is stored in $APP_DIR/.env (root-readable only)."
