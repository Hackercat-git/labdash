"""Extra monitoring: storages, physical disks, network rates, facts exported by the host and a speed test."""
import json
import re
import threading
import time

import requests

from labdash.proxmox import ProxmoxError

SPEED_URL = "https://speed.cloudflare.com"


def storages(resources):
    """One entry per node and storage that reports a size."""
    out = []
    for r in resources or []:
        if r.get("type") == "storage" and r.get("maxdisk"):
            out.append({"node": r.get("node"), "name": r.get("storage"), "used": r.get("disk", 0),
                        "total": r.get("maxdisk"), "online": r.get("status") in (None, "available"),
                        "shared": bool(r.get("shared"))})
    return sorted(out, key=lambda s: (s["node"] or "", s["name"] or ""))


def physical_disks(client, nodes):
    """SMART health and remaining life of the physical disks, or None if the token may not read them."""
    out, seen = [], False
    for node in nodes:
        try:
            items = client._get(f"/nodes/{node}/disks/list")
        except ProxmoxError:
            continue
        seen = True
        for d in items or []:
            wear = d.get("wearout")
            out.append({"node": node, "dev": d.get("devpath"), "model": str(d.get("model") or "?").replace("_", " "),
                        "size": d.get("size", 0), "type": d.get("type"), "health": d.get("health") or "UNKNOWN",
                        "life": wear if isinstance(wear, (int, float)) else None})
    return out if seen else None


def quorum(client):
    """Cluster quorum from ``/cluster/status``; None for a standalone node or when the call fails."""
    try:
        items = client._get("/cluster/status") or []
    except ProxmoxError:
        return None
    cluster = next((i for i in items if i.get("type") == "cluster"), None)
    if not cluster:
        return None
    nodes = [i for i in items if i.get("type") == "node"]
    return {"quorate": bool(cluster.get("quorate")), "nodes": len(nodes), "online": sum(1 for n in nodes if n.get("online"))}


def node_memory(client, nodes):
    """Swap usage per node from ``/nodes/<node>/status`` (one cheap call each); nodes that fail are left out."""
    out = {}
    for node in nodes:
        try:
            st = client._get(f"/nodes/{node}/status") or {}
        except ProxmoxError:
            continue
        swap = st.get("swap") or {}
        out[node] = {"swap_used": swap.get("used", 0), "swap_total": swap.get("total", 0)}
    return out


class NetRates:
    """Turn the cumulative traffic counters of guests into bytes per second."""

    def __init__(self):
        self.last = {}

    def apply(self, summary, resources, now=None):
        now = now or time.time()
        counters = {r.get("vmid"): (r.get("netin", 0), r.get("netout", 0)) for r in resources or []
                    if r.get("type") in ("lxc", "qemu")}
        for g in summary["guests"]:
            cur = counters.get(g["id"])
            prev = self.last.get(g["id"])
            g["net_in"] = g["net_out"] = None
            if cur and prev and now > prev[0] and cur[0] >= prev[1] and cur[1] >= prev[2]:
                g["net_in"] = round((cur[0] - prev[1]) / (now - prev[0]))
                g["net_out"] = round((cur[1] - prev[2]) / (now - prev[0]))
            if cur:
                self.last[g["id"]] = (now, cur[0], cur[1])


def temp_trend(history, temps, rise=10):
    """Per sensor: now, 24 h average and maximum, 7-day average, and whether the last hour is clearly above its own week."""
    out = {}
    for name, now_t in (temps or {}).items():
        week, day, hour = history.temp_stats(name, 168), history.temp_stats(name, 24), history.temp_stats(name, 1)
        if not week or not day or not hour or week[2] < 36:            # about three hours of samples before judging
            continue
        out[name] = {"now": now_t, "avg24": day[0], "max24": day[1], "avg7": week[0], "rising": now_t - week[0] >= rise and hour[0] - week[0] >= rise / 2}
    return out


def _float(v):
    try:
        return round(float(v), 1)
    except (TypeError, ValueError):
        return None


def _num(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _soc(s):
    """What the Wazuh manager saw today (alert levels, agents, latest high-level alerts), from the facts run every 5 minutes."""
    if not isinstance(s, dict):
        return None
    ag = s.get("agents") if isinstance(s.get("agents"), dict) else {}
    levels = {str(k): _num(v) or 0 for k, v in (s.get("levels") or {}).items() if str(k).isdigit()}
    high = [{"ts": str(h.get("ts", ""))[:19], "level": _num(h.get("level")) or 0, "rule": str(h.get("rule", ""))[:10], "agent": str(h.get("agent", ""))[:30],
             "text": str(h.get("text", ""))[:110]} for h in s.get("high") or [] if isinstance(h, dict)][-5:]
    top = [{"rule": str(t.get("rule", ""))[:10], "text": str(t.get("text", ""))[:70], "n": _num(t.get("n")) or 0} for t in s.get("top") or [] if isinstance(t, dict)][:3]
    return {"ts": _num(s.get("ts")), "agents": {"active": _num(ag.get("active")) or 0, "total": _num(ag.get("total")) or 0,
                                                "down": [str(x)[:30] for x in ag.get("down") or []][:20]},
            "levels": levels, "high": high, "top": top, "honeypot": _num(s.get("honeypot")) or 0, "suricata": _num(s.get("suricata")) or 0,
            "sources": [{"ip": str(x.get("ip", ""))[:45], "kind": "honeypot" if x.get("kind") == "honeypot" else "suricata", "n": _num(x.get("n")) or 0}
                        for x in s.get("sources") or [] if isinstance(x, dict) and x.get("ip")][:5],
            "noisy": [{"sid": str(x.get("sid", ""))[:10], "text": str(x.get("text", ""))[:80], "n": _num(x.get("n")) or 0, "disabled": bool(x.get("disabled"))}
                      for x in s.get("noisy") or [] if isinstance(x, dict) and str(x.get("sid", "")).isdigit()][:4],
            "queue_full": {str(k)[:30]: _num(v) or 0 for k, v in (s.get("queue_full") or {}).items()} if isinstance(s.get("queue_full"), dict) else {}}


def _cron_rows(o):
    return [{"name": str(c.get("name", ""))[:40], "ts": _num(c.get("ts")) or 0, "rc": int(_num(c.get("rc")) or 0), "seconds": _num(c.get("seconds")) or 0}
            for c in (o.get("crons") or [])[:40] if isinstance(c, dict)]


def _world_rows(o):
    return [{"ct": str(w.get("ct", ""))[:6], "bytes": _num(w.get("bytes")) or 0, "changed_ts": _num(w.get("changed_ts")),
             "backup_ts": _num(w.get("backup_ts"))} for w in (o.get("worlds") or [])[:4] if isinstance(w, dict)]


def _ops(o):
    """Daily database dumps, back-up disk growth, the to-be-deleted folder and fail2ban bans, from the facts run every 30 minutes."""
    if not isinstance(o, dict):
        return None
    dumps = [{"kind": str(d.get("kind", ""))[:20], "ts": _num(d.get("ts")), "size": _num(d.get("size")) or 0, "encrypted": bool(d.get("encrypted"))}
             for d in o.get("dumps") or [] if isinstance(d, dict)][:6]
    disk = o.get("disk") if isinstance(o.get("disk"), dict) else None
    if disk:
        size, used, free = _num(disk.get("size")) or 0, _num(disk.get("used")) or 0, _num(disk.get("free")) or 0
        try:
            per_day = float(disk["per_day"]) if disk.get("per_day") is not None else None
        except (TypeError, ValueError):
            per_day = None
        days_left = int(free / per_day) if per_day and per_day > 0 else None
        disk = {"size": size, "used": used, "free": free, "per_day": per_day, "days_left": days_left}
    try:
        trash = round(float(o["trash_gb"]), 1) if o.get("trash_gb") is not None else None
    except (TypeError, ValueError):
        trash = None
    f2b = {str(k)[:30]: {"now": _num(v.get("now")) or 0, "total": _num(v.get("total")) or 0}
           for k, v in (o.get("f2b") or {}).items() if isinstance(v, dict)} if isinstance(o.get("f2b"), dict) else {}
    items = []
    for t in o.get("trash_items") or []:
        if isinstance(t, dict) and t.get("name"):
            try:
                gb = round(float(t.get("gb")), 1)
            except (TypeError, ValueError):
                gb = 0.0
            items.append({"name": str(t["name"])[:60], "days": _num(t.get("days")) or 0, "gb": gb})
    vw = o.get("vw_failed") if isinstance(o.get("vw_failed"), dict) else None
    if vw:
        vw = {"n": _num(vw.get("n")) or 0, "ips": [{"ip": str(x.get("ip", ""))[:45], "n": _num(x.get("n")) or 0} for x in vw.get("ips") or [] if isinstance(x, dict)][:3]}
    ctd = [{"id": str(c.get("id", ""))[:6], "n": _num(c.get("n")) or 0, "gb": round(float(c.get("gb") or 0), 1), "newest": _num(c.get("newest"))}
           for c in o.get("ct_dumps") or [] if isinstance(c, dict) and str(c.get("id", "")).isdigit()][:6]
    tot = o.get("ct_dumps_total") if isinstance(o.get("ct_dumps_total"), dict) else None
    ports = [{"ct": str(p.get("ct", ""))[:6], "name": str(p.get("name", ""))[:30], "port": _num(p.get("port")) or 0, "ts": _num(p.get("ts")) or 0}
             for p in o.get("new_ports") or [] if isinstance(p, dict) and _num(p.get("port"))][:10]
    return {"crons": _cron_rows(o), "worlds": _world_rows(o), "ts": _num(o.get("ts")), "dumps": dumps, "disk": disk, "trash_gb": trash, "trash_items": items[:6], "f2b": f2b, "vw_failed": vw,
            "ct_dumps": ctd, "ct_dumps_total": {"n": _num(tot.get("n")) or 0, "gb": round(float(tot.get("gb") or 0), 1)} if tot else None, "new_ports": ports}


def _net(n):
    """Docker containers, LAN devices and probing statistics from the half-hourly host facts run."""
    n = n if isinstance(n, dict) else {}
    docker = [{"ct": str(c.get("ct", "")), "name": str(c.get("name", ""))[:40], "image": str(c.get("image", ""))[:60], "state": str(c.get("state", ""))[:20],
               "status": str(c.get("status", ""))[:40], "restarts": _num(c.get("restarts")) or 0, "health": str(c.get("health", ""))[:20]}
              for c in n.get("docker") or [] if isinstance(c, dict) and c.get("name")]
    lan = [{"ip": str(d["ip"]), "mac": str(d["mac"]).lower()} for d in n.get("lan") or []
           if isinstance(d, dict) and re.match(r"^\d+\.\d+\.\d+\.\d+$", str(d.get("ip", ""))) and d.get("mac")]
    a = n.get("attacks") if isinstance(n.get("attacks"), dict) else None
    if a:
        a = {"requests": _num(a.get("requests")) or 0, "e4xx": _num(a.get("e4xx")) or 0, "e5xx": _num(a.get("e5xx")) or 0,
             "top_paths": [str(p)[:60] for p in a.get("top_paths") or []][:6],
             "scanners": [{"ip": str(s.get("ip", ""))[:45], "hits": _num(s.get("hits")) or 0, "sus": _num(s.get("sus")) or 0,
                           "paths": [str(p)[:60] for p in s.get("paths") or []][:3]} for s in a.get("scanners") or [] if isinstance(s, dict)][:10]}
    lg = n.get("logs") if isinstance(n.get("logs"), dict) else {}
    ct = {str(k): {"errors": _num(v.get("errors")) or 0, "top": [str(t)[:30] for t in v.get("top") or []][:3]}
          for k, v in (lg.get("ct") or {}).items() if isinstance(v, dict)}
    host = lg.get("host") if isinstance(lg.get("host"), dict) else None
    logs = {"ct": ct, "host": {"errors": _num(host.get("errors")) or 0, "top": [str(t)[:30] for t in host.get("top") or []][:3]} if host else None,
            "ssh_failed": _num(lg.get("ssh_failed")) or 0}
    return {"docker": docker, "lan": lan, "attacks": a, "logs": logs, "ts": _num(n.get("ts"))}


def _health(h):
    """The daily hardware facts, cleaned: SMART details, processes on old libraries, old kernel, snapshot ages."""
    h = h if isinstance(h, dict) else {}
    smart = [{"dev": str(s.get("dev", ""))[:20], "model": str(s.get("model", ""))[:40], "temp": _num(s.get("temp")),
              "realloc": _num(s.get("realloc")) or 0, "pending": _num(s.get("pending")) or 0, "hours": _num(s.get("hours")),
              "life": _num(s.get("life")), "written_tb": _float(s.get("written_tb"))}
             for s in h.get("smart") or [] if isinstance(s, dict) and s.get("dev")]
    restart = {str(k): _num(v) for k, v in (h.get("restart") or {}).items() if _num(v)}
    snaps = [{"id": str(s["id"]), "name": str(s["name"])[:40], "ts": int(s["ts"])} for s in h.get("snapshots") or []
             if isinstance(s, dict) and s.get("id") and s.get("name") and _num(s.get("ts"))]
    return {"smart": smart, "restart": restart, "kernel_stale": bool(h.get("kernel_stale")), "snapshots": snaps, "ts": _num(h.get("ts"))}


def _safe_updates(items):
    """Results of ``labdash-safe-update.sh`` (newest last)."""
    out = []
    for i in items if isinstance(items, list) else []:
        if isinstance(i, dict) and _num(i.get("ts")) and i.get("ct") and i.get("status") in ("ok", "rolled_back", "rollback_failed", "failed"):
            out.append({"ts": int(i["ts"]), "ct": str(i["ct"]), "name": str(i.get("name", ""))[:40], "status": i["status"],
                        "packages": _num(i.get("packages")) or 0, "reason": str(i.get("reason", ""))[:200]})
    return out[-10:]


def load_facts(path, now=None, max_age=1800):
    """Facts written by ``install/pve-host-facts.sh``: temperatures (only when fresh) and pending updates."""
    empty = {"temps": {}, "updates": {}, "security": {}, "updates_ts": None, "copies": [], "copies_ts": None, "failed": {}, "failed_ts": None,
             "health": {"smart": [], "restart": {}, "kernel_stale": False, "snapshots": [], "ts": None},
             "net": {"docker": [], "lan": [], "attacks": None, "ts": None}, "safe_updates": [], "cpu": {}, "soc": None, "ops": None}
    if not path:
        return empty
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        temps = {str(k): float(v) for k, v in (d.get("temps") or {}).items()}
        fresh = (now or time.time()) - float(d.get("ts", 0)) <= max_age
        updates = {str(k): int(v) for k, v in (d.get("updates") or {}).items()}
        copies = [{"name": str(c["name"]), "files": int(c["files"]), "copied": int(c["copied"]), "bytes": int(c["bytes"])}
                  for c in d.get("copies") or []]
        failed = {str(k): [str(u)[:60] for u in v][:10] for k, v in (d.get("failed") or {}).items() if v}
        security = {str(k): int(v) for k, v in (d.get("security") or {}).items()}
        cpu = {str(k): round(float(v), 2) for k, v in (d.get("cpu") or {}).items() if _num(v) is not None and float(v) >= 0}
        return {"soc": _soc(d.get("soc")), "ops": _ops(d.get("ops")), "cpu": cpu if fresh else {}, "safe_updates": _safe_updates(d.get("safe_updates")), "net": _net(d.get("net")), "health": _health(d.get("health")), "temps": temps if fresh else {}, "updates": updates, "security": security, "updates_ts": d.get("updates_ts"),
                "failed": failed, "failed_ts": d.get("failed_ts"),
                "copies": copies, "copies_ts": d.get("copies_ts")}
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return empty


class SpeedTest:
    """Download, upload and latency against Cloudflare's public speed test endpoint."""

    def __init__(self, cfg, history):
        cfg = cfg or {}
        self.enabled = bool(cfg.get("enabled"))
        self.interval = max(1, cfg.get("interval_hours", 12)) * 3600
        self.down_bytes = int(cfg.get("download_mb", 25)) * 1_000_000
        self.up_bytes = int(cfg.get("upload_mb", 10)) * 1_000_000
        self.history = history
        self.running = False
        self.error = None
        self._last_start = 0
        self._lock = threading.Lock()

    def measure(self):
        with requests.Session() as s:   # the first request pays for DNS and TLS, the second one is the latency
            s.get(f"{SPEED_URL}/__down?bytes=0", timeout=10).raise_for_status()
            start = time.time()
            s.get(f"{SPEED_URL}/__down?bytes=0", timeout=10).raise_for_status()
            ping = (time.time() - start) * 1000
        start, size = time.time(), 0
        with requests.get(f"{SPEED_URL}/__down?bytes={self.down_bytes}", stream=True, timeout=30) as r:
            r.raise_for_status()
            for chunk in r.iter_content(65536):
                size += len(chunk)
        down = size * 8 / max(0.001, time.time() - start) / 1e6
        start = time.time()
        requests.post(f"{SPEED_URL}/__up", data=bytes(self.up_bytes), timeout=60).raise_for_status()
        up = self.up_bytes * 8 / max(0.001, time.time() - start) / 1e6
        return round(down, 1), round(up, 1), round(ping)

    def run(self):
        try:
            self.history.add_speed(*self.measure())
            self.error = None
        except requests.RequestException as e:
            self.error = e.__class__.__name__
        finally:
            self.running = False

    def trigger(self, min_gap=60):
        """Start a measurement in the background. False if one is running or the previous one was just started."""
        with self._lock:
            if not self.enabled or self.running or time.time() - self._last_start < min_gap:
                return False
            self.running, self._last_start = True, time.time()
        threading.Thread(target=self.run, daemon=True).start()
        return True

    def start(self):
        if self.enabled:
            threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        time.sleep(120)
        while True:
            last = self.history.speeds(1)
            if not last or time.time() - last[-1]["t"] >= self.interval:
                self.trigger()
            time.sleep(900)

    def get(self):
        return {"enabled": self.enabled, "running": self.running, "error": self.error,
                "results": self.history.speeds(60) if self.enabled else []}
