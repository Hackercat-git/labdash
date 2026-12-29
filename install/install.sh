#!/usr/bin/env bash
#
# Labdash installer for Debian and Ubuntu. Run as root inside the container or VM that
# should host the dashboard. The script is idempotent: running it again upgrades Labdash.
#
#   curl -fsSL https://raw.githubusercontent.com/Hackercat-git/labdash/main/install/install.sh | bash
#
# Optional environment variables:
#   REPO_URL   git repository to install from (default: the official repository)
#   BRANCH     branch or tag to install (default: main)
#
set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/Hackercat-git/labdash.git}"
BRANCH="${BRANCH:-main}"
APP_DIR=/opt/labdash
CONF_DIR=/etc/labdash
DATA_DIR=/var/lib/labdash
SERVICE_USER=labdash

info() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
fail() { printf '\033[1;31mError:\033[0m %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || fail "This script must be run as root."
command -v apt-get >/dev/null 2>&1 || fail "Only Debian and Ubuntu are supported (apt-get not found)."

info "Installing system packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y --no-install-recommends python3 python3-venv python3-pip git ca-certificates

info "Creating service user and directories"
id "$SERVICE_USER" >/dev/null 2>&1 || useradd --system --home-dir "$DATA_DIR" --shell /usr/sbin/nologin "$SERVICE_USER"
mkdir -p "$CONF_DIR" "$DATA_DIR"
chown "$SERVICE_USER:$SERVICE_USER" "$DATA_DIR"
chown root:"$SERVICE_USER" "$CONF_DIR"
chmod 750 "$CONF_DIR"

info "Fetching Labdash ($BRANCH)"
if [ -d "$APP_DIR/.git" ]; then
  git -C "$APP_DIR" fetch --quiet --depth 1 origin "$BRANCH"
  git -C "$APP_DIR" reset --quiet --hard FETCH_HEAD
else
  rm -rf "$APP_DIR"
  git clone --quiet --depth 1 --branch "$BRANCH" "$REPO_URL" "$APP_DIR"
fi

info "Installing the application into a virtual environment"
[ -x "$APP_DIR/venv/bin/python" ] || python3 -m venv "$APP_DIR/venv"
"$APP_DIR/venv/bin/pip" install --quiet --upgrade pip
"$APP_DIR/venv/bin/pip" install --quiet --upgrade "$APP_DIR"

ln -sf "$APP_DIR/venv/bin/labdash-setup" /usr/local/bin/labdash-setup
ln -sf "$APP_DIR/venv/bin/labdash-hashpw" /usr/local/bin/labdash-hashpw
ln -sf "$APP_DIR/install/update.sh" /usr/local/bin/labdash-update
ln -sf "$APP_DIR/install/update.sh" /usr/local/bin/labdash-rollback

info "Installing the systemd service"
if [ ! -f "$CONF_DIR/labdash.env" ]; then
  printf '# Secrets for Labdash. Keep this file private.\nDISCORD_BOT_TOKEN=\n' > "$CONF_DIR/labdash.env"
  chmod 600 "$CONF_DIR/labdash.env"
fi
cp "$APP_DIR/install/labdash.service" /etc/systemd/system/labdash.service
cp "$APP_DIR/config.example.yaml" "$CONF_DIR/config.example.yaml"
systemctl daemon-reload
systemctl enable labdash >/dev/null 2>&1

if [ -f "$CONF_DIR/config.yaml" ]; then
  chown "$SERVICE_USER:$SERVICE_USER" "$CONF_DIR/config.yaml"
  chmod 600 "$CONF_DIR/config.yaml"
  systemctl restart labdash
  info "Labdash is running. Check it with: systemctl status labdash"
else
  cat <<MSG

Labdash is installed, but it still needs a configuration file.

  1. Create it interactively:   labdash-setup --output $CONF_DIR/config.yaml
  2. Give the service access:   chown $SERVICE_USER:$SERVICE_USER $CONF_DIR/config.yaml
  3. Start the dashboard:       systemctl start labdash
  4. Follow the log:            journalctl -u labdash -f

To enable Discord alerts, put DISCORD_BOT_TOKEN in $CONF_DIR/labdash.env.
To upgrade later, run:          labdash-update
MSG
fi
