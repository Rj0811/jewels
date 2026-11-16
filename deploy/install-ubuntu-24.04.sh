#!/usr/bin/env bash
set -Eeuo pipefail

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Run with: sudo bash deploy/install-ubuntu-24.04.sh"
  exit 1
fi
REPO_DIR="/opt/jewels"
if [[ ! -f "$REPO_DIR/server.py" || ! -f "$REPO_DIR/requirements.txt" ]]; then
  echo "Expected repository checkout at $REPO_DIR with server.py and requirements.txt."
  echo "Clone branch xauusd-paper-trading-integration there first."
  exit 1
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y python3 python3-venv python3-pip git ufw fail2ban unattended-upgrades

if ! id jewels >/dev/null 2>&1; then
  useradd --system --home-dir /var/lib/jewels --create-home --shell /usr/sbin/nologin jewels
fi
install -d -o root -g jewels -m 0750 "$REPO_DIR"
chown -R root:jewels "$REPO_DIR"
find "$REPO_DIR" -type d -exec chmod 0750 {} +
find "$REPO_DIR" -type f -exec chmod 0640 {} +
install -d -o jewels -g jewels -m 0750 /var/lib/jewels
install -d -o root -g root -m 0750 /etc/jewels

if [[ ! -f /etc/jewels/jewels.env ]]; then
  cat > /etc/jewels/jewels.env <<'ENV'
JEWELS_HOST=127.0.0.1
JEWELS_PORT=3000
JEWELS_PAPER_LEDGER=/var/lib/jewels/xauusd_trades.json
ENV
fi
chown root:jewels /etc/jewels/jewels.env
chmod 0640 /etc/jewels/jewels.env

python3 -m venv "$REPO_DIR/.venv"
"$REPO_DIR/.venv/bin/pip" install --disable-pip-version-check --no-cache-dir -r "$REPO_DIR/requirements.txt"
install -o root -g root -m 0644 "$REPO_DIR/deploy/jewels.service" /etc/systemd/system/jewels.service
systemctl daemon-reload
systemctl enable jewels.service

# Preserve SSH access before enabling UFW; no public web ports are opened.
ufw allow OpenSSH
ufw default deny incoming
ufw default allow outgoing
ufw --force enable
systemctl enable --now fail2ban
systemctl enable --now unattended-upgrades || true

echo
echo "Installed. Review SSH access before disconnecting."
echo "Start service: sudo systemctl start jewels"
echo "Status:        sudo systemctl status jewels"
echo "Logs:          sudo journalctl -u jewels -f"
echo "Local health:  curl http://127.0.0.1:3000/api/health"
echo "Next: install and authenticate Tailscale, then run:"
echo "  sudo tailscale serve --bg 3000"
echo "Do NOT enable Tailscale Funnel or open TCP 3000/443 in the Oracle security list."
