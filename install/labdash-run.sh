#!/bin/sh
# labdash-run NAME command [arguments]: run a cron job and remember how it ended, so the dashboard can show failures.
# Only the exit code and duration are kept, never the output (it may contain secrets). The environment is not changed.
name=$1
shift
dir="${LABDASH_STATE:-/var/lib/labdash-facts}/cron-status"
start=$(date +%s)
"$@"
rc=$?
end=$(date +%s)
case "$name" in
    *[!A-Za-z0-9._-]* | "") exit "$rc" ;;
esac
mkdir -p "$dir" 2>/dev/null &&
    printf '{"name": "%s", "ts": %s, "rc": %s, "seconds": %s}\n' "$name" "$end" "$rc" "$((end - start))" > "$dir/$name.tmp" &&
    mv "$dir/$name.tmp" "$dir/$name.json"
exit "$rc"
