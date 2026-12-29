"""Watch the outside of your setup: when your domains expire, whether their mail DNS is sound and unchanged, and what the
internet can see of your public address.

* **Domain expiry** - RDAP (free, no account). Some registries (.nl) do not publish an expiry date; that is shown, not alarmed.
* **Mail DNS** - SPF, DMARC and MX through DNS-over-HTTPS. A change of those records, a missing DMARC or a lax SPF is reported.
* **Public address** - the public IP (api.ipify.org) and what Shodan's free InternetDB knows about it: open ports and CVEs.
  Only the IP address leaves the house, no name or credential. "No information" is the good answer.

All lookups are injectable so the tests never touch the network; state lives in ``webwatch_state.json``.
"""
import json
import os
import re
import threading
import time

import requests

UA = {"User-Agent": "labdash"}
DOMAIN = re.compile(r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?\.[a-z]{2,}$")
IPV4 = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")
WARN_DAYS = (60, 30, 7)


def rdap(domain, timeout=20):
    """{'expires': epoch or None, 'registered': 'YYYY-MM-DD' or None, 'status': [...]}"""
    r = requests.get("https://rdap.org/domain/" + domain, headers={**UA, "Accept": "application/rdap+json"}, timeout=timeout)
    r.raise_for_status()
    j = r.json()
    events = {e.get("eventAction"): str(e.get("eventDate", "")) for e in j.get("events") or []}
    exp = events.get("expiration")
    try:
        expires = int(time.mktime(time.strptime(exp[:19], "%Y-%m-%dT%H:%M:%S"))) if exp else None
    except ValueError:
        expires = None
    return {"expires": expires, "registered": (events.get("registration") or "")[:10] or None, "status": [str(s) for s in j.get("status") or []][:4]}


def doh(name, rtype, timeout=15):
    r = requests.get("https://cloudflare-dns.com/dns-query", params={"name": name, "type": rtype},
                     headers={**UA, "accept": "application/dns-json"}, timeout=timeout)
    r.raise_for_status()
    return [str(a.get("data", "")) for a in r.json().get("Answer") or []]


def public_ip(timeout=10):
    ip = requests.get("https://api.ipify.org?format=json", headers=UA, timeout=timeout).json().get("ip", "")
    if not IPV4.match(str(ip)):
        raise ValueError("no usable address")
    return ip


def internetdb(ip, timeout=15):
    """{'ports': [...], 'vulns': [...], 'hostnames': [...]}; empty lists when the internet knows nothing about the address."""
    r = requests.get("https://internetdb.shodan.io/" + ip, headers=UA, timeout=timeout)
    if r.status_code == 404:
        return {"ports": [], "vulns": [], "hostnames": []}
    r.raise_for_status()
    j = r.json()
    return {"ports": sorted(int(p) for p in j.get("ports") or []), "vulns": sorted(str(v) for v in j.get("vulns") or [])[:20],
            "hostnames": [str(h) for h in j.get("hostnames") or []][:5]}


def mail_records(domain, query=doh, selectors=()):
    """SPF, DMARC, MX and (optionally) DKIM selector presence, plus the problems they show."""
    txt = [t.strip('"') for t in query(domain, "TXT")]
    spf = next((t for t in txt if t.lower().startswith("v=spf1")), None)
    dmarc = next((t.strip('"') for t in query("_dmarc." + domain, "TXT") if t.strip('"').lower().startswith("v=dmarc1")), None)
    mx = sorted(m.split()[-1].rstrip(".").lower() for m in query(domain, "MX") if m.strip())
    dkim = {s: bool(query(f"{s}._domainkey.{domain}", "TXT") or query(f"{s}._domainkey.{domain}", "CNAME")) for s in selectors}
    issues = []
    if mx or spf:                                   # a domain that neither sends nor receives mail needs nothing else
        if not spf:
            issues.append("no SPF record")
        elif re.search(r"[+?]all\b", spf):
            issues.append("SPF allows every sender (+all or ?all)")
        if not dmarc:
            issues.append("no DMARC record")
        elif re.search(r"\bp=none\b", dmarc, re.I):
            issues.append("DMARC policy is only 'none'")
    for s, ok in dkim.items():
        if not ok:
            issues.append(f"DKIM selector '{s}' not found")
    return {"spf": spf, "dmarc": dmarc, "mx": mx, "dkim": dkim, "issues": issues}


class WebWatch:
    def __init__(self, cfg, state_path="webwatch_state.json", rdap=rdap, mail=mail_records, ip=public_ip, idb=internetdb, clock=time.time):
        cfg = cfg if isinstance(cfg, dict) else {}
        self.enabled = bool(cfg.get("enabled"))
        self.domains = [str(d).lower() for d in cfg.get("domains") or [] if DOMAIN.match(str(d).lower())]
        self.mail_on = cfg.get("mail", True)
        self.selectors = [str(s) for s in cfg.get("dkim_selectors") or [] if re.match(r"^[\w-]{1,40}$", str(s))]
        self.ip_on = bool(cfg.get("public_ip", True))
        self.interval = float(cfg.get("interval_hours", 12)) * 3600
        self.state_path, self._rdap, self._mail, self._ip, self._idb, self._clock = state_path, rdap, mail, ip, idb, clock
        self.on_events = None
        self.rows, self.exposure, self.checked = [], None, None
        self._lock = threading.Lock()

    def start(self):
        if self.enabled and (self.domains or self.ip_on):
            threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        time.sleep(60)
        while True:
            try:
                self.refresh()
            except Exception:                       # the loop must never stop
                pass
            time.sleep(self.interval)

    def _load(self):
        try:
            with open(self.state_path, encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, d):
        try:
            tmp = self.state_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f)
            os.replace(tmp, self.state_path)
        except OSError:
            pass

    def refresh(self):
        st = self._load()
        domains, ev = st.setdefault("domains", {}), []
        now = self._clock()
        rows = []
        for d in self.domains:
            row = {"domain": d, "expires": None, "days": None, "registered": None, "mail": None, "ok": False}
            mem = domains.setdefault(d, {"sent": [], "mail": None, "issues": []})
            try:
                r = self._rdap(d)
                row.update(expires=r["expires"], registered=r["registered"], ok=True)
                if r["expires"]:
                    row["days"] = int((r["expires"] - now) // 86400)
                    due = [w for w in WARN_DAYS if row["days"] <= w]
                    if due and f"exp{min(due)}" not in mem["sent"]:
                        ev.append((f"Domain expires in {max(row['days'], 0)} days: {d}", "Renew it at your registrar; an expired domain takes your sites and mail with it.",
                                   "bad" if min(due) <= 7 else "warn"))
                    mem["sent"] = sorted(set(mem["sent"]) | {f"exp{x}" for x in due})
                    if row["days"] > WARN_DAYS[0]:
                        mem["sent"] = []                      # renewed: start over next year
            except (requests.RequestException, ValueError, KeyError):
                pass
            if self.mail_on:
                try:
                    m = self._mail(d, selectors=self.selectors)
                    row["mail"] = m
                    snap = {"spf": m["spf"], "dmarc": m["dmarc"], "mx": m["mx"]}
                    if mem["mail"] is not None and snap != mem["mail"]:
                        ev.append((f"Mail DNS changed: {d}", "; ".join(f"{k}: {mem['mail'].get(k)} -> {snap[k]}" for k in snap if snap[k] != mem["mail"].get(k))[:400]
                                   + ". If you did not do this, check your DNS provider.", "warn"))
                    mem["mail"] = snap
                    new_issues = [i for i in m["issues"] if i not in mem["issues"]]
                    if new_issues:
                        ev.append((f"Mail DNS problem: {d}", ", ".join(new_issues) + ". Mail from this domain is easier to forge or may land in spam.", "warn"))
                    mem["issues"] = m["issues"]
                except (requests.RequestException, ValueError, KeyError):
                    pass
            rows.append(row)
        exposure = None
        if self.ip_on:
            try:
                ip = self._ip()
                info = self._idb(ip)
                exposure = {"ip": ip, **info, "changed": bool(st.get("ip") and st["ip"] != ip)}
                if st.get("ip") and st["ip"] != ip:
                    ev.append(("Public IP address changed", f"{st['ip']} -> {ip}. Check dynamic DNS and port forwards.", "info"))
                seen = set(st.get("ports") or [])
                fresh = [p for p in info["ports"] if p not in seen]
                if st.get("ports") is not None and fresh and st.get("ip") == ip:
                    ev.append((f"New open port(s) visible from the internet: {', '.join(map(str, fresh))}", f"On {ip}. Is that a port forward you made on purpose?", "warn"))
                newv = [v for v in info["vulns"] if v not in set(st.get("vulns") or [])]
                if newv:
                    ev.append((f"Internet scanners link {len(newv)} CVE(s) to your address", ", ".join(newv[:5]) + f" on {ip}.", "bad"))
                st.update(ip=ip, ports=info["ports"], vulns=info["vulns"])
            except (requests.RequestException, ValueError, KeyError):
                exposure = None
        self._save(st)
        with self._lock:
            self.rows, self.exposure, self.checked = rows, exposure, int(now)
        if ev and self.on_events:
            self.on_events(ev)

    def get(self):
        with self._lock:
            return {"enabled": self.enabled, "domains": list(self.rows), "exposure": self.exposure, "checked": self.checked}
