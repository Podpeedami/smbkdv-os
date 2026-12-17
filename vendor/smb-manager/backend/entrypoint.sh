#!/bin/bash
set -Eeuo pipefail

mkdir -p /srv/samba /etc/samba /state /run/samba
chmod 755 /srv/samba

if [ ! -f /etc/samba/smb.conf ]; then
  cat > /etc/samba/smb.conf <<'EOF'
[global]
    workgroup = WORKGROUP
    server string = SMB Manager
    security = user
    map to guest = Bad User
    server min protocol = SMB2
    smb ports = 445
    load printers = no
    disable spoolss = yes
    log level = 1
EOF
fi

# Ensure guest access is enabled in an existing persistent smb.conf.
sed -i 's/^[[:space:]]*map to guest[[:space:]]*=.*/    map to guest = Bad User/' /etc/samba/smb.conf

# Always include application-managed shares.
grep -qxF 'include = /etc/samba/shares.conf' /etc/samba/smb.conf || \
  printf '\ninclude = /etc/samba/shares.conf\n' >> /etc/samba/smb.conf

touch /etc/samba/shares.conf

# Recreate Linux accounts from persistent application state after container recreation.
if [ -f /state/state.json ]; then
  python - <<'PY2'
import json, subprocess
from pathlib import Path
p=Path("/state/state.json")
try:
    state=json.loads(p.read_text())
except Exception:
    state={"users": []}
for u in state.get("users", []):
    if subprocess.run(["id", "-u", u], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode != 0:
        subprocess.run(["useradd", "-M", "-s", "/usr/sbin/nologin", u], check=False)
for item in state.get("groups", []):
    name = item.get("name") if isinstance(item, dict) else item
    gid = item.get("gid") if isinstance(item, dict) else None
    if not name:
        continue
    exists = subprocess.run(["getent", "group", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    if not exists:
        command = ["groupadd"]
        if gid is not None:
            command += ["-g", str(gid)]
        command += ["--", name]
        subprocess.run(command, check=True)
    actual = subprocess.run(["getent", "group", name], capture_output=True, text=True, check=True).stdout.strip().split(":")
    if gid is not None and int(actual[2]) != int(gid):
        raise SystemExit("Managed group GID mismatch for " + name)
    members = item.get("members", []) if isinstance(item, dict) else []
    for member in members:
        if member in state.get("users", []):
            subprocess.run(["usermod", "-aG", name, member], check=False)
PY2
fi

# Samba needs the private directories for its databases.
mkdir -p /etc/samba/private /var/lib/samba/private
chmod 700 /etc/samba/private /var/lib/samba/private

# Run Samba and FastAPI in the same container.
smbd -F --no-process-group -s /etc/samba/smb.conf &
SMBD_PID=$!

python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 &
API_PID=$!

cleanup() {
  trap - TERM INT
  kill -TERM "$API_PID" "$SMBD_PID" 2>/dev/null || true
  wait "$API_PID" 2>/dev/null || true
  wait "$SMBD_PID" 2>/dev/null || true
}

trap cleanup TERM INT

# If either service exits, stop the other one and let Docker restart the container.
set +e
wait -n "$SMBD_PID" "$API_PID"
status=$?
set -e
cleanup
exit "$status"
