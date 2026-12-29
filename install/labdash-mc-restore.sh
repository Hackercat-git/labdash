#!/bin/sh
# Put a Minecraft world backup back, run INSIDE the server container:  labdash-mc-restore [archive]
# Without an argument it only lists the backups. The current world is kept as world.before-<time>, never deleted.
set -eu
MC_DIR="${MC_DIR:-/srv/mc}"
OUT="${MC_BACKUP_DIR:-/srv/mc-backups}"
if [ $# -ne 1 ]; then ls -1 "$OUT"; echo "Restore one with: $0 <name>"; exit 0; fi
file="$OUT/$(basename "$1")"
tar -tzf "$file" >/dev/null   # refuse a broken archive before touching anything
systemctl stop minecraft.service
mv "$MC_DIR/world" "$MC_DIR/world.before-$(date +%Y%m%d-%H%M%S)"
tar -xzf "$file" -C "$MC_DIR"
chown -R mc: "$MC_DIR/world"
systemctl start minecraft.service
echo "restored $(basename "$file")"
