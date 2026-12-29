#!/bin/bash
export PATH="$PATH:/usr/local/sbin:/usr/sbin:/sbin"  # cron has a short PATH: pct lives in /usr/sbin
# Update the packages of Proxmox containers with a way back. Runs on the Proxmox host (cron or by hand).
#
#   labdash-safe-update.sh              dry run: lists what would be upgraded per container, changes nothing
#   labdash-safe-update.sh --apply      really do it
#   labdash-safe-update.sh --only 107   one container only (also works with --apply)
#
# Containers on plain directory storage cannot be snapshotted, so the safety net is a sparse copy of the disk image:
#   1. stop the container, copy its disk to /var/lib/vz/labdash-preupdate/<id>.raw, start it again
#   2. apt-get upgrade, optionally reboot the container
#   3. health check: container runs, no more failed systemd units than before, every docker container that ran before runs again
#      (stopped ones get one docker start), optional URL answers
#   4. fine -> delete the copy. Not fine -> stop the container, put the old disk back, start it, report "rolled_back".
# Needs enough free space for one copy. One container at a time; a lock keeps two runs apart.
#
# /etc/labdash-safe-update.conf, one container per line:   <ctid>|<health url or ->|<reboot: yes|no>
#   107|http://10.0.0.50:8080/|no
#   126|-|yes
# Results go to /var/lib/labdash-facts/safe-update.jsonl; pve-host-facts.sh hands them to Labdash, which reports them.
# While it runs /run/labdash-maintenance exists, so the watchdog stays quiet.
set -u
CBEFORE=
NOTE=
CONF=/etc/labdash-safe-update.conf
STATE=/var/lib/labdash-facts
KEEP=/var/lib/vz/labdash-preupdate
LOG="$STATE/safe-update.jsonl"
APPLY=0
ONLY=""
while [ $# -gt 0 ]; do
    case "$1" in
        --apply) APPLY=1 ;;
        --only) ONLY="${2:-}"; shift ;;
        *) echo "usage: $0 [--apply] [--only <ctid>]"; exit 2 ;;
    esac
    shift
done
[ -f "$CONF" ] || { echo "No $CONF yet. One line per container: <ctid>|<health url or ->|<reboot yes|no>"; exit 1; }
mkdir -p "$STATE" "$KEEP"
exec 9>/run/labdash-safe-update.lock
flock -n 9 || { echo "another run is busy"; exit 1; }
if [ "$APPLY" = 1 ]; then
    touch /run/labdash-maintenance
    trap 'rm -f /run/labdash-maintenance; unmark' EXIT
fi

LCT="${LABDASH_CT:-133}"
mark() { # ctid: tell Labdash which container is being worked on, so its stop and start do not alert
    local f
    f=$(mktemp)
    printf '{"ct": "%s", "until": %s}\n' "$1" "$(($(date +%s) + 2400))" > "$f"
    pct push "$LCT" "$f" /var/lib/labdash/safe-update-active.json --perms 644 >/dev/null 2>&1
    rm -f "$f"
}
unmark() { pct exec "$LCT" -- rm -f /var/lib/labdash/safe-update-active.json >/dev/null 2>&1 </dev/null; }

record() { # ctid name status packages reason
    python3 - "$@" >> "$LOG" <<'PY'
import json, sys, time
ct, name, status, packages, reason = sys.argv[1:6]
print(json.dumps({"ts": int(time.time()), "ct": ct, "name": name, "status": status, "packages": int(packages or 0), "reason": reason[:200]}))
PY
    tail -n 200 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
}

waitup() { # ctid seconds
    local i
    for ((i = 0; i < $2; i += 3)); do
        pct exec "$1" -- true >/dev/null 2>&1 && return 0
        sleep 3
    done
    return 1
}

failed_units() { pct exec "$1" -- sh -c 'systemctl --failed --no-legend --plain 2>/dev/null | wc -l' </dev/null 2>/dev/null | tr -dc '0-9'; }

containers() { # ctid -> names of the running docker containers, sorted (empty without docker)
    pct exec "$1" -- sh -c 'command -v docker >/dev/null 2>&1 && docker ps --format "{{.Names}}" 2>/dev/null | sort' </dev/null 2>/dev/null
}

containers_back() { # ctid -> 0 when every container of $CBEFORE runs again; tries docker start once, fills NOTE and REASON
    local id=$1 missing i
    [ -n "$CBEFORE" ] || return 0
    for i in 1 2 3 4 5 6; do
        missing=$(comm -23 <(printf '%s\n' "$CBEFORE") <(containers "$id"))
        [ -z "$missing" ] && return 0
        # shellcheck disable=SC2086
        [ "$i" -eq 3 ] && { pct exec "$id" -- docker start $missing </dev/null >/dev/null 2>&1; NOTE="started again: ${missing//$'\n'/ }"; }
        sleep 10
    done
    # shellcheck disable=SC2086
    REASON="docker containers not running: ${missing//$'\n'/ }"
    return 1
}

healthy() { # ctid url failed_before
    local id=$1 url=$2 before=$3 now i
    [ "$(pct status "$id" | awk '{print $2}')" = running ] || { REASON="container is not running"; return 1; }
    waitup "$id" 60 || { REASON="container does not answer"; return 1; }
    sleep 15
    now=$(failed_units "$id")
    if [ "${now:-0}" -gt "${before:-0}" ]; then REASON="more failed systemd units than before (${before:-0} -> ${now:-0})"; return 1; fi
    containers_back "$id" || return 1
    if [ "$url" != "-" ]; then
        for ((i = 0; i < ${LABDASH_HEALTH_TRIES:-18}; i++)); do # heavy apps (Wazuh) need minutes to answer
            curl -ksf -m 15 -o /dev/null "$url" && return 0
            sleep 10
        done
        REASON="$url does not answer"
        return 1
    fi
    return 0
}

stop_ct() { pct shutdown "$1" --timeout 90 >/dev/null 2>&1 || pct stop "$1" >/dev/null 2>&1; [ "$(pct status "$1" | awk '{print $2}')" = stopped ]; }

disk_of() { # ctid -> path of the root disk image
    local vol
    vol=$(awk -F'[ ,]' '/^rootfs:/{print $2}' "/etc/pve/lxc/$1.conf")
    pvesm path "$vol" 2>/dev/null
}

while IFS='|' read -r id url reboot <&3; do
    case "$id" in "" | \#*) continue ;; esac
    [ -n "$ONLY" ] && [ "$ONLY" != "$id" ] && continue
    url=${url:--}
    reboot=${reboot:-no}
    name=$(pct config "$id" 2>/dev/null | awk '/^hostname:/{print $2}')
    [ -n "$name" ] || { echo "CT $id: not found"; continue; }
    if [ "$(pct status "$id" | awk '{print $2}')" != running ]; then echo "CT $id ($name): not running, skipped"; continue; fi
    if ! pct exec "$id" -- sh -c 'command -v apt-get >/dev/null' </dev/null 2>/dev/null; then echo "CT $id ($name): no apt, skipped"; continue; fi
    pct exec "$id" -- sh -c 'apt-get update -qq' </dev/null >/dev/null 2>&1
    # shellcheck disable=SC2016
    list=$(pct exec "$id" -- sh -c 'apt-get -s upgrade 2>/dev/null | awk "/^Inst /{print \$2}"' </dev/null 2>/dev/null)
    count=$(printf '%s\n' "$list" | grep -c .)
    if [ "$count" -eq 0 ]; then echo "CT $id ($name): up to date"; continue; fi
    if [ "$APPLY" != 1 ]; then
        echo "CT $id ($name): would upgrade $count package(s): $(printf '%s\n' "$list" | head -n 8 | tr '\n' ' ')$([ "$count" -gt 8 ] && echo '...') | health: $url | reboot: $reboot"
        continue
    fi

    echo "CT $id ($name): upgrading $count package(s)"
    disk=$(disk_of "$id")
    if [ -z "$disk" ] || [ ! -f "$disk" ]; then record "$id" "$name" failed "$count" "no plain disk image to copy"; echo "  no disk image, skipped"; continue; fi
    need=$(du -k "$disk" | awk '{print $1}')
    free=$(df -Pk "$KEEP" | awk 'NR==2{print $4}')
    if [ "$free" -lt $((need + need / 5 + 5242880)) ]; then record "$id" "$name" failed "$count" "not enough free space for the safety copy"; echo "  not enough space, skipped"; continue; fi
    before=$(failed_units "$id")
    CBEFORE=$(containers "$id")
    NOTE=""
    mark "$id"
    copy="$KEEP/$id.raw"
    if ! stop_ct "$id"; then record "$id" "$name" failed "$count" "could not stop the container"; echo "  could not stop, skipped"; pct start "$id" >/dev/null 2>&1; continue; fi
    if ! cp --sparse=always --preserve=all "$disk" "$copy"; then
        rm -f "$copy"; pct start "$id" >/dev/null 2>&1
        record "$id" "$name" failed "$count" "safety copy failed"; echo "  copy failed, skipped"; continue
    fi
    pct start "$id" >/dev/null 2>&1
    if ! waitup "$id" 90; then REASON="container did not start for the upgrade"; ok=0
    else
        REASON=""
        pct exec "$id" -- sh -c 'DEBIAN_FRONTEND=noninteractive timeout 1500 apt-get -y -o Dpkg::Options::=--force-confold -o Dpkg::Options::=--force-confdef upgrade' </dev/null >/dev/null 2>&1
        rc=$?
        [ "$reboot" = yes ] && { pct reboot "$id" >/dev/null 2>&1; sleep 10; }
        if [ $rc -ne 0 ]; then REASON="apt-get upgrade failed (exit $rc)"; ok=0
        elif healthy "$id" "$url" "$before"; then ok=1
        else ok=0; fi
    fi
    if [ "$ok" = 1 ]; then
        rm -f "$copy"
        record "$id" "$name" ok "$count" "$([ "$reboot" = yes ] && echo 'rebooted')${NOTE:+ ($NOTE)}"
        echo "  ok"
        continue
    fi
    echo "  FAILED: $REASON - restoring the old disk"
    if stop_ct "$id" && mv -f "$copy" "$disk" && pct start "$id" >/dev/null 2>&1; then
        record "$id" "$name" rolled_back "$count" "$REASON"
        echo "  rolled back"
    else
        record "$id" "$name" rollback_failed "$count" "$REASON; the old disk is in $copy"
        echo "  ROLLBACK FAILED, the old disk is in $copy"
    fi
done 3< "$CONF"
# a finished weekly run reports in, so the dashboard notices when the job stops running at all
if [ "$APPLY" = 1 ] && [ -z "$ONLY" ] && [ -x /usr/local/bin/labdash-ping ]; then /usr/local/bin/labdash-ping safe-update || true; fi
