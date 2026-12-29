#!/bin/sh
# Weekly: which TCP ports listen inside each running container, compared with the previous run. A new port is worth a
# look (new service, or something that should not be there). Reports to Labdash as heartbeat "ports".
export PATH="$PATH:/usr/local/sbin:/usr/sbin:/sbin"
PING="${PORTS_PING:-/usr/local/bin/labdash-ping}"
STATE="${PORTS_STATE:-/var/lib/labdash-ports}"
mkdir -p "$STATE"
now="$STATE/now"
: > "$now"
for id in $(pct list 2>/dev/null | awk 'NR>1 && $2=="running"{print $1}'); do
    # listening sockets that are reachable from outside the container; loopback and random high ports change all the time
    pct exec "$id" -- ss -Hltn 2>/dev/null </dev/null | awk -v id="$id" '{a=$4; p=a; sub(/.*:/,"",p)
        if (a !~ /^127\./ && a !~ /^\[::1\]/ && p+0 < 32768) print id ":" p}' >> "$now"
done
sort -u -o "$now" "$now"
if [ ! -f "$STATE/known" ]; then
    cp "$now" "$STATE/known"
    echo "first run: $(wc -l < "$now") ports remembered"
    "$PING" ports "first run" || true
    exit 0
fi
new=$(comm -13 "$STATE/known" "$now" | tr '\n' ' ')
sort -u "$STATE/known" "$now" -o "$STATE/known"
if [ -n "$new" ]; then
    echo "new ports: $new"
    "$PING" ports fail "new listening ports (container:port): $new" || true
    exit 0
fi
echo "no new ports"
"$PING" ports "no new ports" || true
