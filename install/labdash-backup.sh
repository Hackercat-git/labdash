#!/bin/bash
export PATH="$PATH:/usr/local/sbin:/usr/sbin:/sbin"  # cron has a short PATH: pct lives in /usr/sbin
# Encrypted backup of the Labdash configuration and data (config.yaml with its tokens, alert settings, history, heartbeat
# state, host key) from the Labdash container to a second machine. Run it on the Proxmox host (cron, daily).
#
#   restore:  openssl enc -d -aes-256-cbc -pbkdf2 -pass file:/root/.labdash-backup-key -in labdash-YYYYmmdd-HHMM.tar.gz.enc | tar xz -C /
#             then: systemctl restart labdash   (inside the container)
#
# Settings (environment, or /root/.labdash-backup.env):
#   LABDASH_CT=133  BACKUP_DEST=/mnt/pve/backupnode-backup/labdash-config  BACKUP_KEY=/root/.labdash-backup-key  BACKUP_KEEP=14
#   BACKUP_PING=/usr/local/bin/labdash-ping   (reports heartbeat "labdash-backup"; skipped when missing)
set -uo pipefail
# shellcheck source=/dev/null
[ -f /root/.labdash-backup.env ] && . /root/.labdash-backup.env
CT="${LABDASH_CT:-133}"
DEST="${BACKUP_DEST:-/mnt/pve/backupnode-backup/labdash-config}"
KEY="${BACKUP_KEY:-/root/.labdash-backup-key}"
KEEP="${BACKUP_KEEP:-14}"
PING="${BACKUP_PING:-/usr/local/bin/labdash-ping}"
BEAT=labdash-backup

report() {   # report ok|fail [message]
    [ -x "$PING" ] || return 0
    if [ "$1" = ok ]; then "$PING" "$BEAT" || true; else "$PING" "$BEAT" fail "${2:-failed}" || true; fi
}
fail() { echo "labdash-backup: $1" >&2; rm -f "${out:-}.part"; report fail "$1"; exit 1; }

[ -s "$KEY" ] || fail "key file $KEY is missing or empty"
mkdir -p "$DEST" || fail "cannot create $DEST"
if ! touch "$DEST/.w" 2>/dev/null; then fail "$DEST is not writable (is the storage mounted?)"; fi
rm -f "$DEST/.w"
out="$DEST/labdash-$(date +%Y%m%d-%H%M).tar.gz.enc"

# the history database is copied with SQLite's online backup so it is consistent while Labdash writes to it
# shellcheck disable=SC2016  # the single quotes are on purpose: the command runs inside the container
pct exec "$CT" -- sh -c 'cd /var/lib/labdash 2>/dev/null && /opt/labdash/venv/bin/python -c "
import sqlite3
s = sqlite3.connect(\"history.db\"); d = sqlite3.connect(\"/tmp/history.snap\"); s.backup(d); d.close(); s.close()" 2>/dev/null
    tar -C / -czf - --exclude=var/lib/labdash/history.db --exclude=var/lib/labdash/history.db-wal --exclude=var/lib/labdash/history.db-shm \
        etc/labdash var/lib/labdash tmp/history.snap; rc=$?; rm -f /tmp/history.snap; exit $rc' \
    | openssl enc -aes-256-cbc -pbkdf2 -salt -pass "file:$KEY" -out "$out.part" || fail "creating the archive failed"

# prove that it can be read back before it counts
listing=$(openssl enc -d -aes-256-cbc -pbkdf2 -pass "file:$KEY" -in "$out.part" | tar tz 2>/dev/null) || true
if ! grep -q "etc/labdash/config.yaml" <<<"$listing"; then
    fail "the archive does not contain etc/labdash/config.yaml"
fi
mv "$out.part" "$out"
# keep the newest $KEEP
# shellcheck disable=SC2012
ls -1t "$DEST"/labdash-*.tar.gz.enc 2>/dev/null | tail -n +"$((KEEP + 1))" | while read -r old; do rm -f "$old"; done
report ok
echo "labdash-backup: wrote $out"
