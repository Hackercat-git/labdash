#!/bin/sh
# Hourly Minecraft world backup, run INSIDE the server container. Keeps the newest $MC_KEEP archives.
# Saving is paused while tar reads, so the copy is consistent; it is switched on again whatever happens.
set -eu
MC_DIR="${MC_DIR:-/srv/mc}"
OUT="${MC_BACKUP_DIR:-/srv/mc-backups}"
FIFO="${MC_FIFO:-/run/minecraft.stdin}"
KEEP="${MC_KEEP:-48}"
say() { if [ -p "$FIFO" ]; then echo "$1" > "$FIFO"; fi; }
mkdir -p "$OUT"
# nothing changed since the last archive: keep the older ones instead of filling the list with copies
last=$(find "$OUT" -name 'world-*.tar.gz' | sort | tail -n 1)
if [ -n "$last" ] && [ -z "$(find "$MC_DIR/world" -type f -newer "$last" ! -name session.lock | head -n 1)" ]; then
    exit 0
fi
trap 'say save-on' EXIT
say save-off
say "save-all flush"
sleep "${MC_FLUSH_WAIT:-10}"
new="$OUT/world-$(date +%Y%m%d-%H%M%S).tar.gz"
tar -czf "$new.tmp" -C "$MC_DIR" world
mv "$new.tmp" "$new"
find "$OUT" -name 'world-*.tar.gz' | sort -r | tail -n +$((KEEP + 1)) | while IFS= read -r old; do rm -f "$old"; done
