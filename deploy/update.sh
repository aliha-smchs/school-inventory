#!/usr/bin/env bash
# Update to the latest code. Run as root from /opt/it-inventory:  sudo deploy/update.sh
set -euo pipefail
cd /opt/it-inventory
export UV_PYTHON_INSTALL_DIR=/opt/it-inventory/.python
inventory-manage backup_db
git pull --ff-only
uv sync --frozen --no-dev
chmod -R a+rX /opt/it-inventory
install -m 755 deploy/inventory-manage /usr/local/bin/inventory-manage
inventory-manage migrate --noinput
inventory-manage collectstatic --noinput
systemctl restart it-inventory
echo "Updated."
