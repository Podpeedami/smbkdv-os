#!/usr/bin/env bash
set -Eeuo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Run this installer as root." >&2
  exit 1
fi

export DEBIAN_FRONTEND=noninteractive
APP_DIR=/opt/smbkdv
AGENT_DIR=/opt/smb-disk-agent
REPO_RAW=https://raw.githubusercontent.com/Podpeedami/smb-managerKDV/96773fbf6a3c603ab7607e66ef915ba8eba5524a

echo "==> Installing Debian dependencies"
apt-get update
apt-get install -y ca-certificates curl gnupg openssl python3 iproute2 util-linux gdisk parted e2fsprogs

echo "==> Installing Docker Engine from the official Docker repository"
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
. /etc/os-release
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian ${VERSION_CODENAME} stable" > /etc/apt/sources.list.d/docker.list
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
systemctl enable --now docker

echo "==> Creating persistent directories"
install -d -m 0755 /mnt/samba /mnt/smb-manager "$APP_DIR"/{samba,samba-lib,state} "$AGENT_DIR"

echo "==> Installing host disk agent and systemd units"
curl -fsSL "$REPO_RAW/disk-agent/agent.py" -o "$AGENT_DIR/agent.py"
chmod 0755 "$AGENT_DIR/agent.py"
curl -fsSL "$REPO_RAW/disk-agent/smb-disk-agent.service" -o /etc/systemd/system/smb-disk-agent.service
curl -fsSL "$REPO_RAW/disk-agent/smb-disk-mount-root.service" -o /etc/systemd/system/smb-disk-mount-root.service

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

cat > "$APP_DIR/docker-compose.yml" <<'EOF'
services:
  smb-manager:
    image: ghcr.io/podpeedami/smb-managerkdv:latest
    container_name: smb-manager
    restart: unless-stopped
    env_file:
      - .env
    volumes:
      - /mnt/samba:/srv/samba
      - /mnt/smb-manager:/mnt/smb-manager:rshared
      - ./samba:/etc/samba
      - ./samba-lib:/var/lib/samba
      - ./state:/state
      - /run/smb-disk-agent:/run/smb-disk-agent:ro
    ports:
      - "${WEB_PORT:-8082}:8000"
      - "445:445"
      - "139:139"
EOF

echo "==> Enabling host services"
systemctl daemon-reload
systemctl enable smb-disk-mount-root.service smb-disk-agent.service
systemctl start smb-disk-mount-root.service
systemctl restart smb-disk-agent.service

echo "==> Starting SMB Manager"
cd "$APP_DIR"
docker compose pull
docker compose up -d --wait --wait-timeout 90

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
printf 'provisioned_at=%s\\n' "$(date --iso-8601=seconds)" > /var/lib/smbkdv-os/provisioned
chmod 0600 /var/lib/smbkdv-os/provisioned

echo
echo "SMBKDV OS setup completed."
echo "Web interface: http://$(hostname -I | awk '{print $1}'):8082"
SERVER_IP=$(hostname -I)
SERVER_IP=${SERVER_IP%% *}
echo "SMBKDV OS dashboard: http://${SERVER_IP}:8080"
echo "Admin token is stored in $APP_DIR/.env (root-readable only)."
