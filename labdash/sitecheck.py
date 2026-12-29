"""Website health checks for public sites: up, certificate, sitemap, robots.txt, expected text, indexing, mail DNS.

Each entry of ``site_checks`` is ``{name, url, link?, expect_text?, indexable?, min_urls?, dns?}``;
``sitemap: false`` and ``robots: false`` skip those checks for sites that have none (small project pages);
``indexable: false`` marks a site that should stay out of search engines (a robots.txt that blocks everything is then fine). Certificates are
always verified against the system store (these are public sites). ``dns: true`` asks Cloudflare's DNS-over-HTTPS
service for the MX and SPF records of the site's domain (the domain name leaves the network; it is off by default).

A check result is ``{name, ok, level, detail}`` where level is ``ok``, ``warn`` or ``bad``; a site is ``ok`` while
no check is ``bad``.
"""
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

import requests

from labdash import tls
from labdash.certs import check_cert
from labdash.links import safe_url

MAX_BYTES = 2_000_000
DOH = "https://cloudflare-dns.com/dns-query"


def _check(name, level, detail):
    return {"name": name, "ok": level == "ok", "level": level, "detail": detail}


def _get(url, timeout=6):
    start = time.time()
    r = tls.request("GET", url, True, timeout=timeout, allow_redirects=True, stream=True)
    body = r.raw.read(MAX_BYTES, decode_content=True)
    r.close()
    return r, body.decode("utf-8", "replace"), round((time.time() - start) * 1000)


def check_up(url, expect_text=None):
    try:
        r, text, ms = _get(url)
    except requests.RequestException as e:
        return [_check("up", "bad", "unreachable: " + type(e).__name__)], "", None
    out = []
    if r.status_code >= 400:
        out.append(_check("up", "bad", f"HTTP {r.status_code}"))
    else:
        out.append(_check("up", "ok" if ms < 3000 else "warn", f"HTTP {r.status_code}, {ms} ms"))
    if expect_text:
        out.append(_check("text", "ok" if expect_text in text else "bad",
                          "found" if expect_text in text else f"missing: {expect_text[:40]}"))
    return out, text, r


def check_cert_days(host, warn_days=14):
    res = check_cert(host)
    if res["days"] is None:
        return _check("certificate", "bad", res["error"])
    if res["days"] < 0:
        return _check("certificate", "bad", "expired")
    return _check("certificate", "warn" if res["days"] < warn_days else "ok", f"{res['days']} days left")


def check_sitemap(base, min_urls=1):
    try:
        r, text, _ = _get(base.rstrip("/") + "/sitemap.xml")
    except requests.RequestException:
        return _check("sitemap", "bad", "unreachable")
    if r.status_code != 200:
        return _check("sitemap", "bad", f"HTTP {r.status_code}")
    if not re.search(r"<(urlset|sitemapindex)\b", text):
        return _check("sitemap", "bad", "not a sitemap")
    n = len(re.findall(r"<loc>", text))
    if "<sitemapindex" in text:
        return _check("sitemap", "ok" if n else "warn", f"index with {n} sitemap(s)")
    return _check("sitemap", "ok" if n >= min_urls else "warn", f"{n} URLs")


def check_robots(base, expect_block=False):
    try:
        r, text, _ = _get(base.rstrip("/") + "/robots.txt")
    except requests.RequestException:
        return _check("robots.txt", "warn", "unreachable")
    if r.status_code != 200:
        return _check("robots.txt", "warn", f"HTTP {r.status_code}")
    blocks_all = re.search(r"(?im)^user-agent:\s*\*\s*$(?:\r?\n(?!user-agent:).*)*?\r?\ndisallow:\s*/\s*$", text)
    if blocks_all:
        return _check("robots.txt", "ok" if expect_block else "warn",
                      "blocks everything (as expected)" if expect_block else "blocks everything")
    return _check("robots.txt", "ok", "present")


def check_indexable(response, text, expected):
    """``expected`` True means the site should be indexable; False means it should be noindex."""
    header = (response.headers.get("X-Robots-Tag") or "").lower()
    meta = re.search(r'<meta[^>]+name=["\']robots["\'][^>]*content=["\']([^"\']*)', text, re.I)
    noindex = "noindex" in header or bool(meta and "noindex" in meta.group(1).lower())
    if expected and noindex:
        return _check("indexing", "warn", "noindex, but the site should be indexed")
    if expected is False and not noindex:
        return _check("indexing", "warn", "indexable, but should be noindex")
    return _check("indexing", "ok", "noindex" if noindex else "indexable")


def _doh(name, rtype):
    r = requests.get(DOH, params={"name": name, "type": rtype}, headers={"accept": "application/dns-json"}, timeout=5)
    r.raise_for_status()
    return [a.get("data", "") for a in r.json().get("Answer", []) or []]


def check_dns(domain):
    out = []
    try:
        mx = _doh(domain, "MX")
        out.append(_check("MX", "ok" if mx else "warn", f"{len(mx)} record(s)" if mx else "no mail records"))
        txt = _doh(domain, "TXT")
        spf = any("v=spf1" in t for t in txt)
        out.append(_check("SPF", "ok" if spf else "warn", "present" if spf else "missing"))
    except (requests.RequestException, ValueError):
        out.append(_check("DNS", "warn", "lookup failed"))
    return out


def check_site(entry):
    url = entry["url"]
    host = urlsplit(url).hostname or ""
    checks, text, resp = check_up(url, entry.get("expect_text"))
    if urlsplit(url).scheme == "https":
        checks.append(check_cert_days(host))
    if entry.get("sitemap", True):
        checks.append(check_sitemap(url, entry.get("min_urls", 1)))
    if entry.get("robots", True):
        checks.append(check_robots(url, expect_block=entry.get("indexable") is False))
    if resp is not None and "indexable" in entry:
        checks.append(check_indexable(resp, text, bool(entry["indexable"])))
    if entry.get("dns"):
        checks.extend(check_dns(host.removeprefix("www.")))
    return {"name": entry.get("name") or host, "url": url, "link": safe_url(entry.get("link") or url),
            "ok": all(c["level"] != "bad" for c in checks), "checks": checks, "checked": int(time.time())}


class SiteChecker:
    """Run the site checks in a background thread; ``on_update`` receives every new result list."""

    def __init__(self, entries, interval=600, on_update=None, extra_path=None):
        self.base = [e for e in (entries or []) if e.get("url")]
        self.extra_path = extra_path
        self.extras = []
        if extra_path:
            try:
                with open(extra_path, encoding="utf-8") as f:
                    self.extras = [e for e in json.load(f) if isinstance(e, dict) and e.get("name") and safe_url(e.get("url"))]
            except (OSError, ValueError, TypeError):
                pass
        self.interval = interval
        self.on_update = on_update
        self.results = []
        self._lock = threading.Lock()

    @property
    def entries(self):
        names = {e.get("name") for e in self.base}
        return self.base + [e for e in self.extras if e["name"] not in names]

    def _save_extras(self):
        if self.extra_path:
            tmp = self.extra_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.extras, f, indent=1)
            os.replace(tmp, self.extra_path)

    def add_extra(self, name, url, indexable=True):
        """Add a site from the UI (the config file stays untouched) and check it right away."""
        name, url = str(name or "").strip(), safe_url(str(url or "").strip())
        if not 1 <= len(name) <= 60:
            raise ValueError("name must be 1-60 characters")
        if not url or not url.startswith(("http://", "https://")):
            raise ValueError("url must start with http:// or https://")
        with self._lock:
            if any(e.get("name") == name for e in self.entries):
                raise ValueError("a site with that name already exists")
            if len(self.extras) >= 20:
                raise ValueError("at most 20 sites can be added here")
            self.extras.append({"name": name, "url": url, "indexable": bool(indexable)})
            self._save_extras()
        threading.Thread(target=self.refresh, daemon=True).start()

    def remove_extra(self, name):
        with self._lock:
            keep = [e for e in self.extras if e["name"] != name]
            if len(keep) == len(self.extras):
                return False
            self.extras = keep
            self._save_extras()
        with self._lock:
            self.results = [r for r in self.results if r["name"] != name]
        return True

    def refresh(self):
        if not self.entries:
            return
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(self._safe, self.entries))
        with self._lock:
            self.results = results
        if self.on_update:
            self.on_update(results)

    @staticmethod
    def _safe(entry):
        try:
            return check_site(entry)
        except Exception as e:          # one broken entry must never stop the others
            return {"name": entry.get("name") or entry["url"], "url": entry["url"], "link": safe_url(entry["url"]),
                    "ok": False, "checks": [_check("check", "bad", type(e).__name__)], "checked": int(time.time())}

    def start(self):
        def loop():
            while True:
                self.refresh()
                time.sleep(self.interval)
        threading.Thread(target=loop, daemon=True).start()

    def get(self):
        with self._lock:
            return [dict(r, removable=any(e["name"] == r["name"] for e in self.extras)) for r in self.results]
