"""Update radar: compare the version of a running app with the latest GitHub release.

Configure ``update_checks: [{name, repo, current_url, current_path, tls?}]``. ``current_url`` must answer with JSON
without a login (Vaultwarden ``/api/config``, Jellyfin ``/System/Info/Public``, Immich ``/api/server/version``,
Nginx Proxy Manager ``/api/``); ``current_path`` is the dotted key of the version in that JSON (a dict with
major/minor/patch is joined). The latest release is read from the GitHub API every few hours (unauthenticated,
well below the rate limit).
"""
import re
import threading
import time

import requests

from labdash import tls

NUMBERS = re.compile(r"\d+")
REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$")


def parse(version):
    """'v1.37.2' -> (1, 37, 2); anything without digits -> ()."""
    return tuple(int(n) for n in NUMBERS.findall(str(version or "")))


def pick(data, path):
    """Follow a dotted path through JSON; dicts with major/minor/patch|revision become '1.2.3'."""
    for key in filter(None, str(path or "").split(".")):
        data = data[key]
    if isinstance(data, dict):
        data = ".".join(str(data[k]) for k in ("major", "minor", "patch" if "patch" in data else "revision") if k in data)
    return str(data)


def latest_release(repo, timeout=8):
    r = requests.get(f"https://api.github.com/repos/{repo}/releases/latest", timeout=timeout,
                     headers={"Accept": "application/vnd.github+json", "User-Agent": "labdash"})
    r.raise_for_status()
    return str(r.json()["tag_name"]).lstrip("vV")


SECURITY_WORDS = re.compile(r"security|vulnerab|CVE-\d{4}-\d+|GHSA-", re.I)


def latest_notes(repo, timeout=8):
    """What the newest release says: a short excerpt, its page, and whether it mentions a security fix."""
    r = requests.get(f"https://api.github.com/repos/{repo}/releases/latest", timeout=timeout,
                     headers={"Accept": "application/vnd.github+json", "User-Agent": "labdash"})
    r.raise_for_status()
    d = r.json()
    body = str(d.get("body") or "")
    text = re.sub(r"[#*`>]+|\[([^\]]*)\]\([^)]*\)", lambda m: m.group(1) or "", body)
    return {"notes": re.sub(r"\s+", " ", text).strip()[:400], "url": str(d.get("html_url") or ""),
            "security": bool(SECURITY_WORDS.search(body))}


def check(entry, now=None, fetch_latest=latest_release, fetch_notes=None):
    out = {"name": entry["name"], "repo": entry["repo"], "current": None, "latest": None, "behind": False, "ok": False,
           "checked": int(now or time.time())}
    try:
        r = tls.request("GET", entry["current_url"], entry.get("tls"), timeout=6)
        r.raise_for_status()
        out["current"] = pick(r.json(), entry.get("current_path", ""))
    except (requests.RequestException, ValueError, KeyError, TypeError):
        pass
    try:
        out["latest"] = fetch_latest(entry["repo"])
    except (requests.RequestException, ValueError, KeyError, TypeError):
        pass
    cur, new = parse(out["current"]), parse(out["latest"])
    out["ok"] = bool(cur and new)
    out["behind"] = bool(cur and new and new > cur)
    if out["behind"] and fetch_notes:
        try:
            out.update(fetch_notes(entry["repo"]))
        except (requests.RequestException, ValueError, KeyError, TypeError):
            pass
    return out


class UpdateChecker:
    def __init__(self, entries, interval=6 * 3600):
        self.entries = [e for e in (entries or []) if isinstance(e, dict) and e.get("name") and e.get("current_url")
                        and REPO.match(str(e.get("repo", "")))]
        self.interval = interval
        self.results = []
        self.on_update = None
        self._lock = threading.Lock()

    def start(self):
        if self.entries:
            threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            try:
                self.refresh()
            except Exception:              # the loop must never stop
                pass
            time.sleep(self.interval)

    def refresh(self):
        results = [check(e, fetch_notes=latest_notes) for e in self.entries]
        with self._lock:
            self.results = results
        if self.on_update:
            self.on_update(results)

    def get(self):
        with self._lock:
            return list(self.results)
