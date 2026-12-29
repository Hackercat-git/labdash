#!/usr/bin/env bash
# Watches Labdash from OUTSIDE its own container (run it from cron on the Proxmox host, every minute).
# Labdash cannot report its own death, so this script asks /healthz and tells you when it stops answering and when it is back.
#
#   * 3 failed checks in a row (default) -> one "down" message; one "back" message when it answers again.
#   * No repeat messages while it stays down (escalation is Labdash's job, this is the safety net).
#   * Set LABDASH_MAINTENANCE_FILE to a file that exists while you work on the container to silence it.
#
# Settings come from the environment or from the env file (default /root/.labdash-watchdog.env, keep it chmod 600):
#   WATCHDOG_URL=http://10.0.0.45:8080/healthz
#   WATCHDOG_FAILS=3
#   DISCORD_WEBHOOK=https://discord.com/api/webhooks/...        (optional)
#   TELEGRAM_BOT_TOKEN=... and TELEGRAM_CHAT_ID=...             (optional)
# Without a channel the transitions only go to the system log (logger -t labdash-watchdog) and the state file.
set -u

ENV_FILE="${WATCHDOG_ENV_FILE:-/root/.labdash-watchdog.env}"
# shellcheck disable=SC1090
[ -f "$ENV_FILE" ] && . "$ENV_FILE"
URL="${WATCHDOG_URL:-http://10.0.0.45:8080/healthz}"
FAILS="${WATCHDOG_FAILS:-3}"
STATE_DIR="${WATCHDOG_STATE_DIR:-/var/lib/labdash-watchdog}"
MAINT="${LABDASH_MAINTENANCE_FILE:-/run/labdash-maintenance}"
mkdir -p "$STATE_DIR"
STATE="$STATE_DIR/state"                      # "<ok|down> <consecutive failures>"

say() {
  logger -t labdash-watchdog "$1" 2>/dev/null || true
  if [ -n "${DISCORD_WEBHOOK:-}" ]; then
    curl -fsS -m 10 -H 'Content-Type: application/json' \
      -d "$(printf '{"content":"%s"}' "$1")" "$DISCORD_WEBHOOK" >/dev/null 2>&1 || true
  fi
  if [ -n "${TELEGRAM_BOT_TOKEN:-}" ] && [ -n "${TELEGRAM_CHAT_ID:-}" ]; then
    curl -fsS -m 10 --data-urlencode "text=$1" -d "chat_id=$TELEGRAM_CHAT_ID" \
      "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/sendMessage" >/dev/null 2>&1 || true
  fi
  [ -z "${WATCHDOG_ECHO:-}" ] || echo "$1"
}

read -r status count < "$STATE" 2>/dev/null || { status=ok; count=0; }

if curl -fsS -m 5 "$URL" >/dev/null 2>&1; then
  if [ "$status" = down ]; then
    say "Labdash answers again ($URL)."
  fi
  echo "ok 0" > "$STATE"
  exit 0
fi

[ -e "$MAINT" ] && exit 0
count=$((count + 1))
if [ "$status" = ok ] && [ "$count" -ge "$FAILS" ]; then
  status=down
  say "Labdash does not answer ($URL, $count checks in a row). Check CT 133: pct status 133, journalctl -u labdash."
fi
echo "$status $count" > "$STATE"
exit 0
