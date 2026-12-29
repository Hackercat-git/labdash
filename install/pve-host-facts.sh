#!/bin/bash
# Run on the Proxmox host. Writes the CPU temperature and (with --updates) the number of pending apt
# upgrades per running container (plus file counts of copies listed in /etc/labdash-copies.conf) to /var/lib/labdash/host_facts.json inside the Labdash container.
# Usage: pve-host-facts.sh <labdash-ctid> [--updates | --failed | --copies]
#   --updates also counts the pending upgrades of the host itself (key = host name) and lists failed units
#   --health  only refreshes the SMART / restart-needed / snapshot facts (--updates does it too)
#   --net     docker containers, LAN devices and probing of the sites (every 30 minutes)
#   --soc     what the Wazuh manager (SOC container) saw today (every 5 minutes)
#   --ops     daily database dumps, back-up disk growth, the to-be-deleted folder and fail2ban bans (every 30 minutes)
#   --failed  only lists the failed systemd units per running container (cheap, run it every 30 minutes)
# Cron example:
#   */5 * * * * root /usr/local/bin/pve-host-facts.sh 120
#   */30 * * * * root /usr/local/bin/pve-host-facts.sh 120 --failed
#   30 5 * * *  root /usr/local/bin/pve-host-facts.sh 120 --updates
set -u
# cron starts with a short PATH that lacks /usr/sbin (smartctl lives there): the SMART facts were silently empty
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
# shellcheck disable=SC1091
if [ -f /etc/labdash-facts.env ]; then set -a; . /etc/labdash-facts.env; set +a; fi  # optional host settings

CT="${1:?container id of Labdash}"
STATE=/var/lib/labdash-facts
mkdir -p "$STATE"

if [ "${2:-}" = "--updates" ]; then
    : > "$STATE/updates.new"
    : > "$STATE/security.new"
    for id in $(pct list | awk 'NR>1 && $2=="running" {print $1}'); do
        # shellcheck disable=SC2016  # the single quotes are on purpose: the command runs inside the container
        out=$(timeout 300 pct exec "$id" -- sh -c 'command -v apt-get >/dev/null || exit 0
            apt-get update -qq >/dev/null 2>&1
            apt-get -s upgrade 2>/dev/null | grep "^Inst" > /tmp/.labdash-inst
            echo "$(grep -c . /tmp/.labdash-inst) $(grep -ci security /tmp/.labdash-inst)"
            rm -f /tmp/.labdash-inst' </dev/null 2>/dev/null)
        count=${out%% *}
        sec=${out##* }
        case "$count" in
            '' | *[!0-9]*) ;;
            *) echo "$id $count" >> "$STATE/updates.new"
               case "$sec" in '' | *[!0-9]*) ;; *) echo "$id $sec" >> "$STATE/security.new" ;; esac ;;
        esac
    done
    hostinst=$(apt-get -s upgrade 2>/dev/null | grep "^Inst")
    hostcount=$(printf '%s' "$hostinst" | grep -c "^Inst")
    hostsec=$(printf '%s' "$hostinst" | grep -ci security)
    case "$hostcount" in '' | *[!0-9]*) ;; *) echo "$(hostname -s) $hostcount" >> "$STATE/updates.new"; echo "$(hostname -s) ${hostsec:-0}" >> "$STATE/security.new" ;; esac
    mv "$STATE/updates.new" "$STATE/updates"
    mv "$STATE/security.new" "$STATE/security"
    date +%s > "$STATE/updates_ts"
fi

# Hardware and housekeeping facts (daily): SMART details, processes on old libraries per container (and an old kernel on
# the host), and old snapshots. Written as one JSON file; every part is optional.
if [ "${2:-}" = "--updates" ] || [ "${2:-}" = "--health" ]; then
    python3 - > "$STATE/health.json.new" <<'PY' && mv "$STATE/health.json.new" "$STATE/health.json"
import glob, json, os, re, subprocess, time

def run(cmd, timeout=60):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        return ""

out = {"smart": [], "restart": {}, "kernel_stale": False, "snapshots": []}
for line in run(["lsblk", "-dno", "NAME,TYPE"]).splitlines():
    parts = line.split()
    if len(parts) != 2 or parts[1] != "disk":
        continue
    try:
        j = json.loads(run(["smartctl", "-j", "-a", "/dev/" + parts[0]], 30) or "{}")
    except ValueError:
        continue
    if not j.get("model_name"):
        continue
    table = (j.get("ata_smart_attributes") or {}).get("table", [])
    attrs = {a.get("id"): (a.get("raw") or {}).get("value", 0) for a in table}
    norm = {a.get("id"): a.get("value") for a in table}
    nv = j.get("nvme_smart_health_information_log") or {}
    life = next((norm[i] for i in (177, 233, 231) if isinstance(norm.get(i), int)), None)   # SSD life left in percent
    if isinstance(nv.get("percentage_used"), int):
        life = max(0, 100 - nv["percentage_used"])
    written = round(attrs[241] * 512 / 1e12, 1) if attrs.get(241) else (round(nv["data_units_written"] * 512000 / 1e12, 1) if nv.get("data_units_written") else None)
    out["smart"].append({"dev": "/dev/" + parts[0], "model": str(j["model_name"])[:40],
                         "temp": (j.get("temperature") or {}).get("current"),
                         "realloc": attrs.get(5, 0) + nv.get("media_errors", 0), "pending": attrs.get(197, 0) + attrs.get(198, 0),
                         "hours": (j.get("power_on_time") or {}).get("hours"), "life": life, "written_tb": written})
STALE = "grep -lE '[.]so[^ ]* [(]deleted[)]' /proc/[0-9]*/maps 2>/dev/null | wc -l"
ids = [l.split()[0] for l in run(["pct", "list"]).splitlines()[1:] if len(l.split()) > 1 and l.split()[1] == "running"]
for i in ids:
    n = run(["timeout", "30", "pct", "exec", i, "--", "sh", "-c", STALE], 40).strip()
    if n.isdigit() and int(n) > 0:
        out["restart"][i] = int(n)
n = run(["sh", "-c", STALE]).strip()
host = os.uname()[1].split(".")[0]
if n.isdigit() and int(n) > 0:
    out["restart"][host] = int(n)
kernels = sorted(glob.glob("/boot/vmlinuz-*"), key=lambda p: [int(x) if x.isdigit() else 0 for x in re.split(r"[.-]", os.path.basename(p)[8:])])
out["kernel_stale"] = bool(kernels) and os.path.basename(kernels[-1])[8:] != os.uname()[2]
for conf in glob.glob("/etc/pve/lxc/*.conf") + glob.glob("/etc/pve/qemu-server/*.conf"):
    gid, name = os.path.basename(conf).split(".")[0], None
    try:
        for line in open(conf, encoding="utf-8"):
            m = re.match(r"^\[(.+)\]$", line.strip())
            if m:
                name = m.group(1)
            elif name and line.startswith("snaptime:"):
                out["snapshots"].append({"id": gid, "name": name, "ts": int(line.split()[1])})
    except (OSError, ValueError):
        pass
out["ts"] = int(time.time())
print(json.dumps(out))
PY
fi

# Security facts (run every 5 minutes with --soc): what the Wazuh manager in the SOC container saw today.
# Reads the manager's alerts.json inside the container, no password or API key involved. LABDASH_SOC_CT=134
if [ "${2:-}" = "--soc" ]; then
    timeout 60 pct exec "${LABDASH_SOC_CT:-134}" -- python3 - > "$STATE/soc.json.new" 2>/dev/null <<'PY' && [ -s "$STATE/soc.json.new" ] && mv "$STATE/soc.json.new" "$STATE/soc.json"
import json, re, subprocess, time
from collections import Counter

out = {"ts": int(time.time()), "agents": {"active": 0, "total": 0, "down": []}, "levels": {}, "high": [], "honeypot": 0, "suricata": 0, "top": []}
try:
    text = subprocess.run(["/var/ossec/bin/agent_control", "-l"], capture_output=True, text=True, timeout=20).stdout
    for m in re.finditer(r"ID: (\d+), Name: ([^,]+), IP: [^,]+, (\S+)", text):
        if m.group(1) == "000":
            continue
        out["agents"]["total"] += 1
        if m.group(3) == "Active":
            out["agents"]["active"] += 1
        else:
            out["agents"]["down"].append(m.group(2))
except (OSError, subprocess.SubprocessError):
    pass
levels, top, high, src, sigs, queue = Counter(), Counter(), [], Counter(), Counter(), Counter()
try:
    with open("/var/ossec/logs/alerts/alerts.json", encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                j = json.loads(line)
                r = j["rule"]
                lv = int(r["level"])
            except (ValueError, KeyError, TypeError):
                continue
            levels[lv] += 1
            rid = str(r.get("id"))
            if rid in ("100110", "100111", "100100", "100101"):
                ip = str(j.get("data", {}).get("src_ip", ""))[:45]
                if ip:
                    src[(ip, "honeypot" if rid in ("100110", "100111") else "suricata")] += 1
            if rid in ("100100", "100101"):
                al = j.get("data", {}).get("alert", {})
                if isinstance(al, dict) and al.get("signature_id"):
                    sigs[(str(al["signature_id"])[:10], str(al.get("signature", ""))[:80])] += 1
            if rid == "203":
                queue[str(j.get("agent", {}).get("name", ""))[:30]] += 1
            if rid in ("100110", "100111"):
                out["honeypot"] += 1
            elif rid in ("100100", "100101"):
                out["suricata"] += 1
            if lv >= 8:
                top[(rid, str(r.get("description", ""))[:70])] += 1
            if lv >= 10:
                high.append({"ts": str(j.get("timestamp", ""))[:19], "level": lv, "rule": rid, "agent": str(j.get("agent", {}).get("name", ""))[:30], "text": str(r.get("description", ""))[:110]})
except OSError:
    pass
out["levels"] = {str(k): v for k, v in sorted(levels.items())}
out["high"] = high[-5:]
out["top"] = [{"rule": k[0], "text": k[1], "n": n} for k, n in top.most_common(3)]
out["sources"] = [{"ip": k[0], "kind": k[1], "n": n} for k, n in src.most_common(5)]
out["noisy"] = [{"sid": k[0], "text": k[1], "n": n} for k, n in sigs.most_common(4)]
out["queue_full"] = {k: n for k, n in queue.most_common(5) if k}
print(json.dumps(out))
PY
    # mark the noisy Suricata rules that are already switched off on this host (disable.conf), so the dashboard does not suggest them again
    if [ -s "$STATE/soc.json" ] && [ -r /etc/suricata/disable.conf ]; then
        python3 - "$STATE/soc.json" /etc/suricata/disable.conf <<'PY2' 2>/dev/null
import json, re, sys
p, conf = sys.argv[1], sys.argv[2]
sids = {l.strip() for l in open(conf, encoding="utf-8") if re.match(r"^\d+$", l.strip())}
d = json.load(open(p, encoding="utf-8"))
for x in d.get("noisy") or []:
    x["disabled"] = x.get("sid") in sids
open(p, "w", encoding="utf-8").write(json.dumps(d))
PY2
    fi
fi

# Operations facts (run every 30 minutes with --ops): age and size of the daily database dumps, growth of the back-up disk,
# size of the to-be-deleted folder and the fail2ban bans. Reads only names, sizes and counters, no dump contents.
if [ "${2:-}" = "--ops" ]; then
    LABDASH_STATE="$STATE" python3 - > "$STATE/ops.json.new" 2>/dev/null <<'PY' && [ -s "$STATE/ops.json.new" ] && mv "$STATE/ops.json.new" "$STATE/ops.json"
import json, os, re, subprocess, time

state = os.environ["LABDASH_STATE"]
dump_dir = "/mnt/pve/backupnode-backup/db-dumps"
out = {"ts": int(time.time()), "dumps": [], "disk": None, "trash_gb": None, "f2b": {}}
for kind, pat in (("mariadb", r"^mariadb-\d{8}\.sql\.zst(\.age)?$"), ("vaultwarden", r"^vaultwarden-\d{8}\.tar\.zst(\.age)?$")):
    best = None
    try:
        for n in os.listdir(dump_dir):
            if re.match(pat, n):
                st = os.stat(os.path.join(dump_dir, n))
                if best is None or st.st_mtime > best["ts"]:
                    best = {"kind": kind, "ts": int(st.st_mtime), "size": st.st_size, "encrypted": n.endswith(".age")}
    except OSError:
        pass
    out["dumps"].append(best or {"kind": kind, "ts": None, "size": 0, "encrypted": False})
try:
    r = subprocess.run(["df", "-B1", "--output=size,used,avail", "/mnt/pve/backupnode-backup"], capture_output=True, text=True, timeout=15).stdout.split("\n")[1].split()
    size, used, free = (int(x) for x in r[:3])
    hist_file = os.path.join(state, "backup-disk.jsonl")
    hist = []
    try:
        with open(hist_file, encoding="utf-8") as f:
            hist = [json.loads(x) for x in f if x.strip()]
    except (OSError, ValueError):
        pass
    now = int(time.time())
    if not hist or now - hist[-1]["ts"] >= 20 * 3600:
        hist.append({"ts": now, "used": used})
        hist = hist[-60:]
        with open(hist_file, "w", encoding="utf-8") as f:
            f.write("".join(json.dumps(x) + "\n" for x in hist))
    per_day = None
    recent = [h for h in hist if now - h["ts"] <= 21 * 86400]
    if len(recent) >= 3 and recent[-1]["ts"] - recent[0]["ts"] >= 5 * 86400:
        per_day = (recent[-1]["used"] - recent[0]["used"]) / ((recent[-1]["ts"] - recent[0]["ts"]) / 86400)
    out["disk"] = {"size": size, "used": used, "free": free, "per_day": per_day}
except (OSError, subprocess.SubprocessError, IndexError, ValueError):
    pass
try:
    total = 0
    for root, _dirs, files in os.walk("/root/_TE_VERWIJDEREN"):
        for n in files:
            try:
                total += os.lstat(os.path.join(root, n)).st_size
            except OSError:
                pass
    out["trash_gb"] = round(total / 1e9, 1)
    items = []
    for n in os.listdir("/root/_TE_VERWIJDEREN"):
        pth = os.path.join("/root/_TE_VERWIJDEREN", n)
        sz = 0
        for root, _dirs, files in os.walk(pth):
            for f in files:
                try:
                    sz += os.lstat(os.path.join(root, f)).st_size
                except OSError:
                    pass
        if os.path.isfile(pth):
            sz = os.lstat(pth).st_size
        items.append({"name": n[:60], "days": int((time.time() - os.lstat(pth).st_mtime) / 86400), "gb": round(sz / 1e9, 1)})
    out["trash_items"] = sorted(items, key=lambda x: -x["gb"])[:6]
except OSError:
    pass
try:
    cts = {}
    for n in os.listdir("/mnt/pve/backupnode-backup/dump"):
        m = re.match(r"^vzdump-lxc-(\d+)-.*\.tar\.zst$", n)
        if m:
            st = os.stat(os.path.join("/mnt/pve/backupnode-backup/dump", n))
            c = cts.setdefault(m.group(1), {"id": m.group(1), "n": 0, "gb": 0.0, "newest": 0})
            c["n"] += 1
            c["gb"] += st.st_size / 1e9
            c["newest"] = max(c["newest"], int(st.st_mtime))
    out["ct_dumps"] = sorted(({**c, "gb": round(c["gb"], 1)} for c in cts.values()), key=lambda c: -c["gb"])[:6]
    out["ct_dumps_total"] = {"n": sum(c["n"] for c in cts.values()), "gb": round(sum(c["gb"] for c in cts.values()), 1)}
except OSError:
    pass
try:
    r = subprocess.run(["pct", "exec", "118", "--", "journalctl", "-u", "vaultwarden", "--since", "24 hours ago", "--no-pager", "-o", "cat"],
                       capture_output=True, text=True, timeout=30).stdout
    ips = {}
    n_failed = 0
    for line in r.splitlines():
        if "Username or password is incorrect" in line:
            n_failed += 1
            m = re.search(r"IP: ([0-9a-fA-F:.]+)", line)
            if m:
                ips[m.group(1)] = ips.get(m.group(1), 0) + 1
    out["vw_failed"] = {"n": n_failed, "ips": [{"ip": k, "n": v} for k, v in sorted(ips.items(), key=lambda x: -x[1])[:3]]}
except (OSError, subprocess.SubprocessError):
    pass
try:
    seen_file = os.path.join(state, "ports-seen.json")
    try:
        with open(seen_file, encoding="utf-8") as f:
            seen = json.load(f)
    except (OSError, ValueError):
        seen = None
    first_run = seen is None
    seen = seen or {}
    now = int(time.time())
    names = {}
    for line in subprocess.run(["pct", "list"], capture_output=True, text=True, timeout=15).stdout.splitlines()[1:]:
        p = line.split()
        if len(p) >= 3 and p[1] == "running":
            names[p[0]] = p[-1]
    for cid in names:
        try:
            lst = subprocess.run(["pct", "exec", cid, "--", "ss", "-tlnH"], capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        for line in lst.splitlines():
            cols = line.split()
            if len(cols) >= 4 and cols[3].rsplit(":", 1)[-1].isdigit():
                key = cid + ":" + cols[3].rsplit(":", 1)[-1]
                seen.setdefault(key, 0 if first_run else now)
    with open(seen_file, "w", encoding="utf-8") as f:
        json.dump(seen, f)
    out["new_ports"] = [{"ct": k.split(":")[0], "name": names.get(k.split(":")[0], ""), "port": int(k.split(":")[1]), "ts": v}
                        for k, v in seen.items() if v and now - v < 7 * 86400][:10]
except (OSError, subprocess.SubprocessError, ValueError):
    pass
try:
    jails = re.search(r"Jail list:\s*(.*)", subprocess.run(["fail2ban-client", "status"], capture_output=True, text=True, timeout=15).stdout)
    for jail in [j.strip() for j in (jails.group(1) if jails else "").split(",") if j.strip()][:10]:
        t = subprocess.run(["fail2ban-client", "status", jail], capture_output=True, text=True, timeout=15).stdout
        cur = re.search(r"Currently banned:\s*(\d+)", t)
        tot = re.search(r"Total banned:\s*(\d+)", t)
        out["f2b"][jail] = {"now": int(cur.group(1)) if cur else 0, "total": int(tot.group(1)) if tot else 0}
except (OSError, subprocess.SubprocessError):
    pass
# how the cron jobs that run through labdash-run ended, and how big the Minecraft world is
out["crons"], out["worlds"] = [], []
cron_dir = os.path.join(os.environ["LABDASH_STATE"], "cron-status")
for name in sorted(os.listdir(cron_dir) if os.path.isdir(cron_dir) else [])[:40]:
    if name.endswith(".json"):
        try:
            with open(os.path.join(cron_dir, name), encoding="utf-8") as f:
                out["crons"].append(json.load(f))
        except (OSError, ValueError):
            pass
mc = os.environ.get("LABDASH_MC_CT", "136")
# world folders and backup folder inside that container (space separated, shell patterns allowed)
worlds = os.environ.get("LABDASH_MC_WORLDS") or "/srv/mc/world"
backups = os.environ.get("LABDASH_MC_BACKUPS") or "/srv/mc-backups"
if mc.isdigit():
    try:
        r = subprocess.run(["pct", "exec", mc, "--", "sh", "-c", "du -sbc %s | tail -n 1" % worlds], capture_output=True, text=True, timeout=30)
        if r.returncode == 0 and r.stdout.split()[0] != "0":
            world = {"ct": mc, "bytes": int(r.stdout.split()[0])}
            newest = "find %s -type f ! -name session.lock -printf '%%T@\\n' 2>/dev/null | sort -n | tail -n 1"
            for key, where in (("changed_ts", worlds), ("backup_ts", backups)):
                t = subprocess.run(["pct", "exec", mc, "--", "sh", "-c", newest % where], capture_output=True, text=True, timeout=30)
                if t.returncode == 0 and t.stdout.strip():
                    world[key] = int(float(t.stdout.strip()))
            out["worlds"].append(world)
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        pass
print(json.dumps(out))
PY
fi

# Network facts (run every 30 minutes with --net): docker containers per guest, devices on the LAN (ping sweep + ARP table)
# and what probes the sites behind Nginx Proxy Manager (last hour of its access logs). Settings in the environment:
#   LABDASH_LAN=10.0.0.0/24  LABDASH_NPM_CT=112
if [ "${2:-}" = "--net" ]; then
    LABDASH_LAN="${LABDASH_LAN:-10.0.0.0/24}" LABDASH_NPM_CT="${LABDASH_NPM_CT:-112}" python3 - > "$STATE/net.json.new" <<'PY' && mv "$STATE/net.json.new" "$STATE/net.json"
import ipaddress, json, os, re, subprocess, time
from collections import Counter
from datetime import datetime

def run(cmd, timeout=60):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        return ""

out = {"docker": [], "lan": [], "attacks": None, "logs": {"ct": {}, "host": None, "ssh_failed": 0}, "ts": int(time.time())}

def errors(text):
    """(count, top three programs) of journal lines at priority err or worse."""
    names = Counter()
    n = 0
    for line in text.splitlines():
        parts = line.split(None, 4)
        if len(parts) >= 5 and not line.startswith("-- "):
            n += 1
            names[re.sub(r"\[\d+\]:?$|:$", "", parts[3])[:30]] += 1
    return {"errors": n, "top": [k for k, _ in names.most_common(3)]}
ids = [l.split()[0] for l in run(["pct", "list"]).splitlines()[1:] if len(l.split()) > 1 and l.split()[1] == "running"]
out["logs"]["host"] = errors(run(["journalctl", "-p", "err", "--since", "-1 hour", "-q", "--no-pager", "-n", "2000"], 30))
ssh = run(["journalctl", "-u", "ssh", "-u", "sshd", "--since", "-1 hour", "-q", "--no-pager", "-n", "5000"], 30)
out["logs"]["ssh_failed"] = len(re.findall(r"Failed password|Invalid user|authentication failure", ssh))
for i in ids:
    jr = run(["timeout", "20", "pct", "exec", i, "--", "sh", "-c",
              "command -v journalctl >/dev/null && journalctl -p err --since '-1 hour' -q --no-pager -n 2000 2>/dev/null"], 30)
    if jr.strip():
        out["logs"]["ct"][i] = errors(jr)
    raw = run(["timeout", "30", "pct", "exec", i, "--", "sh", "-c",
               "command -v docker >/dev/null && docker ps -a --format '{{.Names}}|{{.Image}}|{{.State}}|{{.Status}}' 2>/dev/null"], 40)
    for line in raw.splitlines():
        p = line.split("|")
        if len(p) != 4:
            continue
        info = run(["timeout", "20", "pct", "exec", i, "--", "docker", "inspect", "--format",
                    "{{.RestartCount}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}|{{.Created}}", p[0]], 30).strip().split("|")
        restarts = int(info[0]) if info and info[0].isdigit() else 0
        health = info[1] if len(info) > 1 else ""
        out["docker"].append({"ct": i, "name": p[0][:40], "image": p[1][:60], "state": p[2], "status": p[3][:40], "restarts": restarts, "health": health})
net = ipaddress.ip_network(os.environ["LABDASH_LAN"], strict=False)
hosts = [str(h) for h in net.hosts()][:512]
sweep = subprocess.Popen(["xargs", "-P", "64", "-I", "{}", "ping", "-c", "1", "-W", "1", "{}"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True)
try:
    sweep.communicate("\n".join(hosts), timeout=90)
except subprocess.SubprocessError:
    sweep.kill()
for line in run(["ip", "neigh", "show"]).splitlines():
    p = line.split()
    if len(p) >= 5 and "lladdr" in p and p[-1] in ("REACHABLE", "STALE", "DELAY", "PROBE") and ipaddress.ip_address(p[0]) in net:
        out["lan"].append({"ip": p[0], "mac": p[p.index("lladdr") + 1].lower()})
npm = os.environ["LABDASH_NPM_CT"]
raw = run(["timeout", "60", "pct", "exec", npm, "--", "sh", "-c", "for f in /data/logs/proxy-host-*_access.log /data/logs/fallback_http_access.log; do tail -n 4000 \"$f\" 2>/dev/null; done"], 70)
LINE = re.compile(r"^\[(\d+/\w+/\d+:\d+:\d+:\d+ [+-]\d+)\] .*? (\d{3}) - (\w+) (\w+) (\S+) \"([^\"]*)\" \[Client ([^\]]+)\]")
SUS = re.compile(r"\.env|\.git|wp-login|wp-admin|xmlrpc|phpmyadmin|/admin|\.php|cgi-bin|/\.aws|/config|passwd|shell|eval\(|union.+select|\.\./", re.I)
cut = time.time() - 3600
total = e4 = e5 = 0
ips, paths = {}, Counter()
for line in raw.splitlines():
    m = LINE.match(line)
    if not m:
        continue
    try:
        ts = datetime.strptime(m.group(1), "%d/%b/%Y:%H:%M:%S %z").timestamp()
    except ValueError:
        continue
    if ts < cut:
        continue
    st, uri, ip = int(m.group(2)), m.group(6), m.group(7)
    total += 1
    e4 += 400 <= st < 500
    e5 += st >= 500
    bad = bool(SUS.search(uri)) or st in (400, 401, 403, 404)
    if bad:
        d = ips.setdefault(ip, {"ip": ip, "hits": 0, "sus": 0, "paths": Counter()})
        d["hits"] += 1
        if SUS.search(uri):
            d["sus"] += 1
            d["paths"][uri[:60]] += 1
            paths[uri[:60]] += 1
def private(ip):
    try:
        return ipaddress.ip_address(ip).is_private
    except ValueError:
        return True
top = sorted(ips.values(), key=lambda d: (d["sus"], d["hits"]), reverse=True)[:10]
out["attacks"] = {"requests": total, "e4xx": e4, "e5xx": e5, "top_paths": [p for p, _ in paths.most_common(6)],
                  "scanners": [{"ip": d["ip"], "hits": d["hits"], "sus": d["sus"], "paths": [p for p, _ in d["paths"].most_common(3)]} for d in top if d["sus"] or (d["hits"] >= 20 and not private(d["ip"]))]}
print(json.dumps(out))
PY
fi

# Failed systemd units per running container: lines "<id> unit unit ..." (only containers with a failure).
if [ "${2:-}" = "--updates" ] || [ "${2:-}" = "--failed" ]; then
    : > "$STATE/failed.new"
    for id in $(pct list | awk 'NR>1 && $2=="running" {print $1}'); do
        # shellcheck disable=SC2016  # the single quotes are on purpose: the command runs inside the container
        units=$(timeout 20 pct exec "$id" -- sh -c 'command -v systemctl >/dev/null && systemctl --failed --no-legend --plain 2>/dev/null | awk "{print \$1}" | tr "\n" " "' </dev/null 2>/dev/null)
        [ -n "${units// /}" ] && echo "$id $units" >> "$STATE/failed.new"
    done
    mv "$STATE/failed.new" "$STATE/failed"
    date +%s > "$STATE/failed_ts"
fi

# Lines "name|source directory|copy directory": count which source files exist in the copy.
if { [ "${2:-}" = "--updates" ] || [ "${2:-}" = "--copies" ]; } && [ -f /etc/labdash-copies.conf ]; then
    python3 - /etc/labdash-copies.conf > "$STATE/copies.json" <<'PY'
import json, os, sys

out = []
for line in open(sys.argv[1], encoding="utf-8"):
    parts = line.strip().split("|")
    if len(parts) != 3 or line.startswith("#"):
        continue
    name, source, copy = parts
    files = copied = size = 0
    for root, _dirs, names in os.walk(source):
        for n in names:
            path = os.path.join(root, n)
            files += 1
            size += os.path.getsize(path)
            other = os.path.join(copy, os.path.relpath(path, source))
            if os.path.isfile(other) and os.path.getsize(other) == os.path.getsize(path):
                copied += 1
    out.append({"name": name, "files": files, "copied": copied, "bytes": size})
print(json.dumps(out))
PY
    date +%s > "$STATE/copies_ts"
fi

# CPU use per running container, in cores, from the cgroup counters (needs two runs at least two minutes apart)
now=$(date +%s)
: > "$STATE/cpu.cur"
for id in $(pct list | awk 'NR>1 && $2=="running" {print $1}'); do
    u=$(awk '/^usage_usec/ {print $2}' "/sys/fs/cgroup/lxc/$id/cpu.stat" 2>/dev/null)
    [ -n "$u" ] && echo "$id $u" >> "$STATE/cpu.cur"
done
if [ -f "$STATE/cpu.prev.ts" ] && [ $((now - $(cat "$STATE/cpu.prev.ts"))) -ge 120 ]; then
    awk -v dt=$((now - $(cat "$STATE/cpu.prev.ts"))) 'NR == FNR {p[$1] = $2; next} ($1 in p) && $2 >= p[$1] {printf "%s\"%s\": %.2f", (n++ ? ", " : ""), $1, ($2 - p[$1]) / (dt * 1000000)}' "$STATE/cpu.prev" "$STATE/cpu.cur" > "$STATE/cpu.json"
    cp "$STATE/cpu.cur" "$STATE/cpu.prev"; echo "$now" > "$STATE/cpu.prev.ts"
elif [ ! -f "$STATE/cpu.prev.ts" ]; then
    cp "$STATE/cpu.cur" "$STATE/cpu.prev"; echo "$now" > "$STATE/cpu.prev.ts"
fi
cpu=$(cat "$STATE/cpu.json" 2>/dev/null)

temp=""
for dir in /sys/class/hwmon/hwmon*; do
    case "$(cat "$dir/name" 2>/dev/null)" in
        k10temp | coretemp | cpu_thermal)
            raw=$(cat "$dir"/temp*_input 2>/dev/null | sort -n | tail -n 1)
            [ -n "$raw" ] && temp=$((raw / 1000))
            ;;
    esac
done

updates=$(awk '{printf "%s\"%s\": %s", (NR > 1 ? ", " : ""), $1, $2}' "$STATE/updates" 2>/dev/null)
security=$(awk '{printf "%s\"%s\": %s", (NR > 1 ? ", " : ""), $1, $2}' "$STATE/security" 2>/dev/null)
updates_ts=$(cat "$STATE/updates_ts" 2>/dev/null || echo null)
temps=""
[ -n "$temp" ] && temps="\"$(hostname -s)\": $temp"

failed=$(awk '{printf "%s\"%s\": [", (NR > 1 ? ", " : ""), $1; for (i = 2; i <= NF; i++) printf "%s\"%s\"", (i > 2 ? ", " : ""), $i; printf "]"}' "$STATE/failed" 2>/dev/null)
failed_ts=$(cat "$STATE/failed_ts" 2>/dev/null || echo null)
health=$(cat "$STATE/health.json" 2>/dev/null)
net=$(cat "$STATE/net.json" 2>/dev/null)
copies=$(cat "$STATE/copies.json" 2>/dev/null)
soc=$(cat "$STATE/soc.json" 2>/dev/null)
ops=$(cat "$STATE/ops.json" 2>/dev/null)
safe=$(tail -n 10 "$STATE/safe-update.jsonl" 2>/dev/null | paste -sd, -)
copies_ts=$(cat "$STATE/copies_ts" 2>/dev/null || echo null)
printf '{"ts": %s, "temps": {%s}, "updates": {%s}, "security": {%s}, "updates_ts": %s, "failed": {%s}, "failed_ts": %s, "copies": %s, "copies_ts": %s, "health": %s, "net": %s, "safe_updates": [%s], "cpu": {%s}, "soc": %s, "ops": %s}\n' \
    "$(date +%s)" "$temps" "$updates" "$security" "$updates_ts" "$failed" "$failed_ts" "${copies:-[]}" "$copies_ts" "${health:-null}" "${net:-null}" "$safe" "$cpu" "${soc:-null}" "${ops:-null}" > "$STATE/facts.json"
pct push "$CT" "$STATE/facts.json" /var/lib/labdash/host_facts.json --perms 0644
