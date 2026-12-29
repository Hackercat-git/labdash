"""Security feed: known vulnerabilities for the software you run, and new certificates for your domains.

* **Vulnerabilities** - for every ``security.watch`` entry the NVD is asked which CVEs affect the *installed* version
  (the version comes from the update radar, or ``version:`` in the entry). NVD marks CVEs that CISA lists as actively
  exploited (KEV); the exploit probability (EPSS) is added from FIRST. Nothing needs an account; ``NVD_API_KEY`` in the
  environment (``security.nvd_key_env``) only raises the rate limit.
* **Certificate watch** - Certificate Transparency (crt.sh) lists every certificate issued for your domains. A name that
  was not there at the first run is reported: it is either a new site of yours or somebody else's certificate.

Everything is fetched through injectable functions, so the tests never touch the network.
"""
import json
import os
import re
import threading
import time

import requests

NVD = "https://services.nvd.nist.gov/rest/json/cves/2.0"
EPSS = "https://api.first.org/data/v1/epss"
CRT = "https://crt.sh/"
RANK = {"low": 1, "medium": 2, "high": 3, "critical": 4}
CPE = re.compile(r"^[a-z0-9_.\-]+:[a-z0-9_.\-]+$")
CVE_ID = re.compile(r"^CVE-\d{4}-\d{4,}$")
DOMAIN = re.compile(r"^[a-z0-9]([a-z0-9.-]*[a-z0-9])?\.[a-z]{2,}$")
UA = {"User-Agent": "labdash"}


def cpe_name(product, version):
    """'jellyfin:jellyfin' + '10.10.3' -> a full CPE 2.3 name for the NVD."""
    return "cpe:2.3:a:%s:%s:*:*:*:*:*:*:*" % (product, str(version).lstrip("vV"))


def parse_cve(item):
    """One NVD ``vulnerabilities`` entry -> the fields we show, or None when it should not be shown."""
    c = item.get("cve") or {}
    cid = str(c.get("id", ""))
    if not CVE_ID.match(cid) or str(c.get("vulnStatus", "")).lower() == "rejected":
        return None
    score, sev = None, None
    metrics = c.get("metrics") or {}
    for key in ("cvssMetricV40", "cvssMetricV31", "cvssMetricV30"):
        if metrics.get(key):
            d = metrics[key][0].get("cvssData") or {}
            score, sev = d.get("baseScore"), str(d.get("baseSeverity", "")).lower() or None
            break
    else:
        if metrics.get("cvssMetricV2"):
            m = metrics["cvssMetricV2"][0]
            score, sev = (m.get("cvssData") or {}).get("baseScore"), str(m.get("baseSeverity", "")).lower() or None
    text = next((d.get("value", "") for d in c.get("descriptions") or [] if d.get("lang") == "en"), "")
    return {"id": cid, "severity": sev if sev in RANK else "medium", "score": score, "kev": bool(c.get("cisaExploitAdd")),
            "summary": re.sub(r"\s+", " ", text).strip()[:260], "published": str(c.get("published", ""))[:10],
            "epss": None, "url": "https://nvd.nist.gov/vuln/detail/" + cid}


def fetch_nvd(cpe, key=None, timeout=25):
    r = requests.get(NVD, params={"cpeName": cpe, "isVulnerable": ""}, timeout=timeout,
                     headers={**UA, **({"apiKey": key} if key else {})})
    r.raise_for_status()
    return r.json().get("vulnerabilities") or []


def fetch_epss(ids, timeout=20):
    out = {}
    for i in range(0, len(ids), 50):
        r = requests.get(EPSS, params={"cve": ",".join(ids[i:i + 50])}, timeout=timeout, headers=UA)
        r.raise_for_status()
        for d in r.json().get("data") or []:
            try:
                out[d["cve"]] = round(float(d["epss"]) * 100, 1)
            except (KeyError, ValueError, TypeError):
                pass
    return out


def fetch_crt(domain, timeout=45):
    r = requests.get(CRT, params={"q": "%." + domain, "output": "json"}, timeout=timeout, headers=UA)
    r.raise_for_status()
    return r.json()


def order(findings):
    return sorted(findings, key=lambda f: (not f["kev"], -RANK.get(f["severity"], 0), -(f["score"] or 0), f["id"]))


class SecurityFeed:
    def __init__(self, cfg, versions, state_path="security_state.json", fetch_nvd=fetch_nvd, fetch_epss=fetch_epss,
                 fetch_crt=fetch_crt, sleep=time.sleep, clock=time.time):
        cfg = cfg if isinstance(cfg, dict) else {}
        self.enabled = bool(cfg.get("enabled"))
        self.watch = [w for w in cfg.get("watch") or [] if isinstance(w, dict) and w.get("name") and CPE.match(str(w.get("cpe", "")))]
        self.ignore = {str(i).upper() for i in cfg.get("ignore") or []}
        self.min_rank = RANK.get(str(cfg.get("min_severity", "high")).lower(), 3)
        self.domains = [str(d).lower() for d in cfg.get("domains") or [] if DOMAIN.match(str(d).lower())]
        self.cert_ignore = [str(x).lower() for x in cfg.get("cert_ignore") or []]
        self.interval = float(cfg.get("interval_hours", 12)) * 3600
        self.key = os.environ.get(cfg.get("nvd_key_env") or "NVD_API_KEY", "") or None
        self.versions, self.state_path = versions, state_path
        self._nvd, self._epss, self._crt, self._sleep, self._clock = fetch_nvd, fetch_epss, fetch_crt, sleep, clock
        self.on_update = None          # called with (findings, apps)
        self.on_certs = None           # called with the list of new certificate names
        self.findings, self.apps, self.certs, self.checked = [], [], {"names": [], "new": [], "ok": None}, None
        self._lock = threading.Lock()

    def start(self):
        if self.enabled and (self.watch or self.domains):
            threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        time.sleep(30)                 # let the update radar read the versions first
        while True:
            try:
                self.refresh()
            except Exception:          # the loop must never stop
                pass
            time.sleep(self.interval)

    def _version(self, w):
        v = w.get("version") or (self.versions() or {}).get(w["name"])
        return str(v).lstrip("vV") if v and re.match(r"^v?\d[\w.+~-]*$", str(v)) else None

    def refresh(self):
        findings, apps = [], []
        for w in self.watch:
            v = self._version(w)
            row = {"name": w["name"], "version": v, "count": 0, "ok": False}
            apps.append(row)
            if not v:
                continue
            try:
                items = self._nvd(cpe_name(w["cpe"], v), self.key)
            except (requests.RequestException, ValueError, KeyError):
                continue
            row["ok"] = True
            for item in items:
                f = parse_cve(item)
                if f and f["id"] not in self.ignore:
                    findings.append({**f, "app": w["name"], "version": v})
                    row["count"] += 1
            if not self.key:
                self._sleep(7)         # five requests per 30 seconds without a key
        ids = sorted({f["id"] for f in findings})
        try:
            epss = self._epss(ids) if ids else {}
        except (requests.RequestException, ValueError, KeyError):
            epss = {}
        for f in findings:
            f["epss"] = epss.get(f["id"])
        findings = order(findings)
        certs = self.refresh_certs()
        with self._lock:
            # an app whose lookup failed keeps its previous findings rather than looking clean
            failed = {a["name"] for a in apps if not a["ok"] and a["version"]}
            kept = [f for f in self.findings if f["app"] in failed]
            self.findings, self.apps, self.certs, self.checked = order(findings + kept), apps, certs, int(self._clock())
        if self.on_update:
            self.on_update(self.get()["findings"], apps)
        if self.on_certs and certs["new"]:
            self.on_certs(certs["new"])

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

    def refresh_certs(self):
        """Names on certificates for the watched domains. The first run is a silent baseline; later runs report new names."""
        if not self.domains:
            return {"names": [], "new": [], "ok": None}
        state = self._load()
        known = state.get("known") or {}
        seen, ok = {}, False
        for d in self.domains:
            try:
                rows = self._crt(d)
            except (requests.RequestException, ValueError):
                continue
            ok = True
            for r in rows if isinstance(rows, list) else []:
                issued = str(r.get("not_before", ""))[:10]
                for name in str(r.get("name_value", "")).lower().split("\n"):
                    name = name.strip()
                    if not name or not (name == d or name.endswith("." + d)) or any(x in name for x in self.cert_ignore):
                        continue
                    if name not in seen or issued > seen[name]["issued"]:
                        seen[name] = {"name": name, "issued": issued, "issuer": str(r.get("issuer_name", ""))[:80]}
        if not ok:
            return {"names": (self.certs or {}).get("names", []), "new": [], "ok": False}
        first_run = "known" not in state
        new = [] if first_run else sorted(n for n in seen if n not in known)
        today = time.strftime("%Y-%m-%d", time.gmtime(self._clock()))
        for n in seen:
            known.setdefault(n, today if not first_run else "baseline")
        self._save({"known": known})
        names = sorted(seen.values(), key=lambda s: s["issued"], reverse=True)[:40]
        recent = {n for n, d in known.items() if d != "baseline" and d >= time.strftime("%Y-%m-%d", time.gmtime(self._clock() - 14 * 86400))}
        for s in names:
            s["new"] = s["name"] in recent
        return {"names": names, "new": new, "ok": True}

    def get(self):
        with self._lock:
            return {"enabled": self.enabled, "findings": list(self.findings), "apps": list(self.apps),
                    "certs": dict(self.certs), "checked": self.checked, "min_severity": [k for k, v in RANK.items() if v == self.min_rank][0]}

    def summary(self):
        f = self.get()["findings"]
        shown = [x for x in f if x["kev"] or RANK.get(x["severity"], 0) >= self.min_rank]
        return {"total": len(f), "important": len(shown), "kev": sum(1 for x in f if x["kev"]),
                "critical": sum(1 for x in f if x["severity"] == "critical")}
