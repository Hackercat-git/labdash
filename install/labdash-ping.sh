#!/usr/bin/env bash
# Tell Labdash that a scheduled job ran (heartbeat). Install on any machine that runs cron jobs:
#   labdash-ping NAME                 job succeeded
#   labdash-ping NAME "note"          job succeeded, with a note shown on the dashboard
#   labdash-ping NAME fail "reason"   job failed (raises an alert right away)
# Settings: LABDASH_URL (default http://10.0.0.45:8080) and the token in /root/.labdash-heartbeat-token
# (or LABDASH_TOKEN_FILE). The token goes in a header, never in the URL.
set -u
name="${1:?usage: labdash-ping NAME [fail] [message]}"
shift
status=ok
if [ "${1:-}" = fail ]; then status=fail; shift; fi
msg="${1:-}"
url="${LABDASH_URL:-http://10.0.0.45:8080}/api/heartbeat/${name}"
token="$(cat "${LABDASH_TOKEN_FILE:-/root/.labdash-heartbeat-token}")"
exec curl -fsS -m 10 -X POST -G -H "X-Token: ${token}" --data-urlencode "status=${status}" --data-urlencode "msg=${msg}" "$url" -o /dev/null
