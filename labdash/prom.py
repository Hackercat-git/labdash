"""Prometheus text format for Grafana or any scraper: ``GET /metrics`` (behind the normal login, Basic auth works)."""
import re

LABEL = re.compile(r'(["\\\n])')


def _esc(v):
    return LABEL.sub(lambda m: {"\n": "\\n"}.get(m.group(1), "\\" + m.group(1)), str(v))


class Out:
    def __init__(self):
        self.lines, self.seen = [], set()

    def add(self, name, value, help_text="", /, **labels):
        if value is None:
            return
        if name not in self.seen:
            self.seen.add(name)
            if help_text:
                self.lines.append(f"# HELP {name} {help_text}")
            self.lines.append(f"# TYPE {name} gauge")
        lab = ",".join(f'{k}="{_esc(v)}"' for k, v in labels.items() if v is not None)
        self.lines.append(f"{name}{{{lab}}} {float(value):g}" if lab else f"{name} {float(value):g}")


def render(d):
    """Text exposition of the status payload ``d``. Every number is optional."""
    o = Out()
    o.add("labdash_info", 1, "Labdash version", version=d.get("version", ""))
    for n in d.get("nodes") or []:
        l = {"node": n.get("name")}
        o.add("labdash_node_up", int(bool(n.get("online"))), "Proxmox node is online", **l)
        o.add("labdash_node_cpu_percent", n.get("cpu"), "Node CPU use", **l)
        o.add("labdash_node_memory_used_bytes", n.get("mem_used"), "", **l)
        o.add("labdash_node_memory_total_bytes", n.get("mem_total"), "", **l)
        o.add("labdash_node_disk_used_bytes", n.get("disk_used"), "", **l)
        o.add("labdash_node_disk_total_bytes", n.get("disk_total"), "", **l)
        o.add("labdash_node_uptime_seconds", n.get("uptime"), "", **l)
    for g in d.get("guests") or []:
        l = {"id": g.get("id"), "name": g.get("name"), "type": g.get("type")}
        o.add("labdash_guest_running", int(bool(g.get("running"))), "Guest is running", **l)
        o.add("labdash_guest_cpu_percent", g.get("cpu"), "", **l)
        o.add("labdash_guest_memory_used_bytes", g.get("mem_used"), "", **l)
        o.add("labdash_guest_memory_total_bytes", g.get("mem_total"), "", **l)
        o.add("labdash_guest_disk_used_bytes", g.get("disk_used"), "", **l)
    for grp in d.get("apps") or []:
        for i in grp.get("items") or []:
            if i.get("ok") is not None:
                o.add("labdash_app_up", int(bool(i["ok"])), "App answers its health check", app=i.get("name"), group=grp.get("name") or grp.get("group"))
                o.add("labdash_app_response_ms", i.get("ms"), "", app=i.get("name"))
    for s in d.get("sites") or []:
        worst = max((("ok", "warn", "bad").index(c.get("level")) if c.get("level") in ("ok", "warn", "bad") else 0 for c in s.get("checks") or []), default=0)
        o.add("labdash_site_problems", int(worst > 0), "A site check is not ok", site=s.get("name"))
    for c in d.get("certs") or []:
        o.add("labdash_cert_days_left", c.get("days"), "Days until the certificate expires", name=c.get("name"))
    for h in d.get("hosts") or []:
        o.add("labdash_host_up", int(bool(h.get("online"))), "", host=h.get("name"))
    for b in d.get("heartbeats") or []:
        o.add("labdash_heartbeat_ok", int(b.get("state") == "ok"), "Scheduled job reported in time", name=b.get("name"))
    for k, v in (d.get("temps") or {}).items():
        o.add("labdash_temperature_celsius", v, "", sensor=k)
    for k, v in (d.get("updates") or {}).items():
        o.add("labdash_pending_updates", v, "Pending apt updates", guest=k)
    for k, v in (d.get("security_updates") or {}).items():
        o.add("labdash_pending_security_updates", v, "", guest=k)
    for s in d.get("storages") or []:
        o.add("labdash_storage_used_bytes", s.get("used"), "", storage=s.get("name"), node=s.get("node"))
        o.add("labdash_storage_total_bytes", s.get("total"), "", storage=s.get("name"), node=s.get("node"))
    v = d.get("vulns")
    if v:
        o.add("labdash_vulnerabilities", v.get("important"), "Known CVEs for installed software", kind="important")
        o.add("labdash_vulnerabilities", v.get("kev"), "", kind="exploited")
    q = d.get("quorum")
    if q:
        o.add("labdash_quorate", int(bool(q.get("quorate"))), "Cluster has quorum")
    return "\n".join(o.lines) + "\n"
