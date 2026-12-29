#!/bin/sh
# After a restart of the Proxmox host: is every guest with onboot=1 running? Reports to Labdash as heartbeat "bootcheck".
# cron:  @reboot root sleep 600 && /usr/local/bin/labdash-bootcheck
export PATH="$PATH:/usr/local/sbin:/usr/sbin:/sbin"
PING="${BOOTCHECK_PING:-/usr/local/bin/labdash-ping}"
down=""
for id in $(pct list 2>/dev/null | awk 'NR>1 && $2!="running"{print $1}'); do
    if pct config "$id" 2>/dev/null | grep -q '^onboot: 1'; then down="$down $id"; fi
done
for id in $(qm list 2>/dev/null | awk 'NR>1 && $3!="running"{print $1}'); do
    if qm config "$id" 2>/dev/null | grep -q '^onboot: 1'; then down="$down $id"; fi
done
if [ -n "$down" ]; then
    echo "not running:$down"
    "$PING" bootcheck fail "not running after restart:$down" || true
    exit 1
fi
echo "all guests with onboot are running"
"$PING" bootcheck "all guests running" || true
