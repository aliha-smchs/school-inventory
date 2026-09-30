#!/usr/bin/env bash
# First-time install on a Linux (systemd) server. Run as root from the checked-out code:
#   sudo git clone <repo> /opt/it-inventory && cd /opt/it-inventory && sudo deploy/install.sh
set -euo pipefail

APP_DIR=/opt/it-inventory
DATA_DIR=/var/lib/it-inventory
ENV_FILE=/etc/it-inventory.env
SERVICE_USER=inventory

[[ $EUID -eq 0 ]] || { echo "Run this with sudo."; exit 1; }
[[ "$(pwd)" == "$APP_DIR" ]] || { echo "Run this from $APP_DIR (clone the code there first)."; exit 1; }
UV=$(command -v uv || true)
[[ -n "$UV" ]] || { echo "Install uv first: https://docs.astral.sh/uv/getting-started/installation/ (then re-run)."; exit 1; }

echo "== Service user and folders"
id -u "$SERVICE_USER" >/dev/null 2>&1 || useradd --system --home "$DATA_DIR" --shell /usr/sbin/nologin "$SERVICE_USER"
install -d -o "$SERVICE_USER" -g "$SERVICE_USER" -m 750 "$DATA_DIR" "$DATA_DIR/media" "$DATA_DIR/imports" "$DATA_DIR/static"
install -d -o "$SERVICE_USER" -g "$SERVICE_USER" -m 700 "$DATA_DIR/backups"

echo "== Python packages"
export UV_PYTHON_INSTALL_DIR="$APP_DIR/.python"   # keep Python where the service user can read it
"$UV" sync --frozen --no-dev
chmod -R a+rX "$APP_DIR"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "== Settings ($ENV_FILE)"
  read -rp "Server name people will type (e.g. inventory): " HOSTNAME_
  read -rp "Server IP address (e.g. 192.168.10.20): " IP_
  read -rp "School name: " SCHOOL_
  read -rp "Time zone (e.g. Europe/London): " TZ_
  SECRET=$("$APP_DIR/.venv/bin/python" -c "import secrets; print(secrets.token_urlsafe(50))")
  cat > "$ENV_FILE" <<ENV
SECRET_KEY=$SECRET
DEBUG=0
ALLOWED_HOSTS=$HOSTNAME_,$IP_,localhost
CSRF_TRUSTED_ORIGINS=http://$HOSTNAME_,http://$IP_
SITE_URL=http://$HOSTNAME_
SCHOOL_NAME=$SCHOOL_
DATA_DIR=$DATA_DIR
STATIC_ROOT=$DATA_DIR/static
TIME_ZONE=$TZ_
USE_HTTPS=0
ENV
  chown root:"$SERVICE_USER" "$ENV_FILE"
  chmod 640 "$ENV_FILE"
fi

install -m 755 deploy/inventory-manage /usr/local/bin/inventory-manage

echo "== Database"
inventory-manage migrate --noinput
inventory-manage collectstatic --noinput
inventory-manage seed_school
inventory-manage check --deploy

echo "== Services"
install -m 644 deploy/it-inventory.service deploy/it-inventory-backup.service deploy/it-inventory-backup.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now it-inventory.service it-inventory-backup.timer

echo
echo "Installed. Create the first admin account with:"
echo "  sudo inventory-manage createsuperuser"
echo "Then open $(grep ^SITE_URL "$ENV_FILE" | cut -d= -f2) in a browser."
