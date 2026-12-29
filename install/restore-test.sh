#!/usr/bin/env bash
export PATH="$PATH:/usr/local/sbin:/usr/sbin:/sbin"  # cron has a short PATH: pct lives in /usr/sbin
# Restore test: restores the newest backup of ONE container (rotating, so every container gets its turn) into a
# throw-away container WITHOUT a network, starts it, checks that it runs, and removes it again. Reports the result to
# Labdash as heartbeat "restore-test" (a success also resets the "time to test a restore" reminder).
# Run it from cron on the Proxmox host, for example monthly. Nothing of the original container is touched.
#
# Settings (environment or /root/.labdash-restore-test.env):
#   RESTORE_ARCHIVE_STORAGE=backupnode-backup   storage that holds the vzdump archives
#   RESTORE_TARGET_STORAGE=local-lvm      where the throw-away container is created
#   RESTORE_TMP_VMID=9990                 id of the throw-away container (must be unused)
#   RESTORE_MAX_GB=8                      skip archives larger than this
#   RESTORE_PING="/usr/local/bin/labdash-ping"   command that reports to Labdash: <cmd> <name> [fail <message>]
set -u
ENV_FILE="${RESTORE_ENV_FILE:-/root/.labdash-restore-test.env}"
# shellcheck disable=SC1090
[ -f "$ENV_FILE" ] && . "$ENV_FILE"
SRC="${RESTORE_ARCHIVE_STORAGE:-backupnode-backup}"
DST="${RESTORE_TARGET_STORAGE:-local-lvm}"
ID="${RESTORE_TMP_VMID:-9990}"
MAXGB="${RESTORE_MAX_GB:-8}"
PING="${RESTORE_PING:-/usr/local/bin/labdash-ping}"
STATE="${RESTORE_STATE:-/var/lib/labdash-restore-test.last}"
MARK="labdash-restore-test"

report_ok() { $PING restore-test "$1" || true; }
report_fail() { echo "FAILED: $1" >&2; $PING restore-test fail "$1" || true; }

cleanup() {
  if pct config "$ID" 2>/dev/null | grep -q "$MARK"; then
    pct stop "$ID" >/dev/null 2>&1 || true
    pct destroy "$ID" --purge >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

# the id must be free, or hold a leftover of an earlier run of this script (recognised by its description)
if pct config "$ID" >/dev/null 2>&1; then
  if pct config "$ID" | grep -q "$MARK"; then cleanup; else report_fail "id $ID is used by another guest"; exit 1; fi
fi

# candidates: lxc archives below the size limit, newest per container
list="$(pvesm list "$SRC" --content backup 2>/dev/null | awk -v max="$MAXGB" 'NR>1 && $1 ~ /vzdump-lxc-/ && $4 <= max*1073741824 {print $5, $1}' | sort -k1,1n -k2,2r)"
[ -n "$list" ] || { report_fail "no lxc archives found on $SRC (or all larger than $MAXGB GB)"; exit 1; }
ids="$(echo "$list" | awk '!s[$1]++ {print $1}')"
last="$(cat "$STATE" 2>/dev/null || echo 0)"
vmid="$(echo "$ids" | awk -v l="$last" '$1 > l {print $1; exit}')"
[ -n "$vmid" ] || vmid="$(echo "$ids" | head -1)"
volid="$(echo "$list" | awk -v v="$vmid" '$1 == v {print $2; exit}')"
echo "$vmid" > "$STATE"
echo "restoring $volid (container $vmid) as $ID"

if ! nice -n 19 pct restore "$ID" "$volid" --storage "$DST" >/dev/null 2>&1; then
  report_fail "restore of $vmid ($volid) failed"; exit 1
fi
pct set "$ID" --description "$MARK" --onboot 0 >/dev/null 2>&1
pct set "$ID" --delete net0 >/dev/null 2>&1 || true
if ! pct start "$ID" >/dev/null 2>&1; then report_fail "container $vmid restored but does not start"; exit 1; fi
ok=0
for _ in $(seq 1 "${RESTORE_TRIES:-30}"); do
  if pct exec "$ID" -- true >/dev/null 2>&1; then ok=1; break; fi
  sleep "${RESTORE_SLEEP:-2}"
done
[ "$ok" = 1 ] || { report_fail "container $vmid started but does not respond"; exit 1; }
state="$(pct exec "$ID" -- sh -c 'systemctl is-system-running 2>/dev/null || echo n/a' 2>/dev/null | tail -1)"
echo "restored container $vmid runs (systemd: $state)"
report_ok "container $vmid ok"
exit 0
