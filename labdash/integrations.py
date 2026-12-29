"""Live statistics from other self-hosted apps (Jellyfin, Seerr, Sonarr, Radarr, Lidarr, Transmission, Pi-hole).

Each widget is configured as ``{name, type, url, link, key_env, user}``. The secret (API key or password) is read
from the environment variable named by ``key_env`` (or from ``key``, discouraged), so secrets never live in the
configuration file. Widgets are polled in the background and cached; a failing widget never affects the others.

A widget result is ``{name, type, link, ok, stats: [{label, value}], items: [{title, sub, pct}], actions: [..]}``.
"""
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import requests

from labdash import tls
from labdash.links import safe_url

ITEM_LIMIT = 5
_ctx = threading.local()        # the ``tls`` setting of the widget being polled on this thread


def _request(method, url, headers=None, timeout=4, **kw):
    r = tls.request(method, url, getattr(_ctx, "tls", None), headers=headers, timeout=timeout, **kw)
    r.raise_for_status()
    return r


def _get(url, headers=None, timeout=4):
    return _request("GET", url, headers, timeout).json()


def _stat(label, value):
    return {"label": label, "value": value}


def _item(title, sub="", pct=None):
    return {"title": str(title)[:80], "sub": str(sub)[:80], "pct": pct}


def _pct(size, left):
    return round(100 * (1 - left / size)) if size else 0


def _rate(bytes_per_s):
    mb = bytes_per_s / 1_000_000
    return f"{mb:.1f} MB/s" if mb >= 0.1 else f"{bytes_per_s / 1000:.0f} kB/s"


# --- Jellyfin -----------------------------------------------------------------------------------------------------

def jellyfin(base, key, user=None):
    headers = {"X-Emby-Token": key}
    counts = _get(base + "/Items/Counts", headers)
    sessions = _get(base + "/Sessions", headers)
    playing = [s for s in sessions if s.get("NowPlayingItem")]
    items = [_item(s["NowPlayingItem"].get("Name", "?"), s.get("UserName", "")) for s in playing[:ITEM_LIMIT]]
    stats = [_stat("Movies", counts.get("MovieCount", 0)), _stat("Series", counts.get("SeriesCount", 0)),
             _stat("Songs", counts.get("SongCount", 0)), _stat("Playing now", len(playing))]
    return stats, items


def jellyfin_scan(base, key, user=None):
    _request("POST", base + "/Library/Refresh", {"X-Emby-Token": key})


# --- Seerr --------------------------------------------------------------------------------------------------------

REQUEST_STATUS = {1: "pending approval", 2: "approved", 3: "declined"}
MEDIA_STATUS = {3: "processing", 4: "partly available", 5: "available"}


def seerr(base, key, user=None):
    headers = {"X-Api-Key": key}
    c = _get(base + "/api/v1/request/count", headers)
    stats = [_stat("Pending", c.get("pending", 0)), _stat("Processing", c.get("processing", 0)),
             _stat("Available", c.get("available", 0))]
    items = []
    recent = _get(base + f"/api/v1/request?take={ITEM_LIMIT}&sort=added", headers).get("results", [])
    for r in recent:
        media = r.get("media") or {}
        kind = "movie" if r.get("type") == "movie" else "tv"
        title = f"#{media.get('tmdbId')}"
        try:
            info = _get(base + f"/api/v1/{kind}/{media.get('tmdbId')}", headers)
            title = info.get("title") or info.get("name") or title
        except (requests.RequestException, ValueError):
            pass
        status = MEDIA_STATUS.get(media.get("status")) if r.get("status") == 2 else None
        items.append(_item(title, status or REQUEST_STATUS.get(r.get("status"), "")))
    return stats, items


# --- Sonarr / Radarr / Lidarr -------------------------------------------------------------------------------------

def _arr(version, title_of, params):
    def fetch(base, key, user=None):
        headers = {"X-Api-Key": key}
        queue = _get(f"{base}/api/{version}/queue?pageSize={ITEM_LIMIT}&{params}", headers)
        missing = _get(f"{base}/api/{version}/wanted/missing?pageSize=1", headers)
        stats = [_stat("Queued", queue.get("totalRecords", 0)), _stat("Missing", missing.get("totalRecords", 0))]
        items = [_item(title_of(r), r.get("status", ""), _pct(r.get("size", 0), r.get("sizeleft", 0)))
                 for r in queue.get("records", [])]
        return stats, items
    return fetch


def _movie(r):
    return (r.get("movie") or {}).get("title") or r.get("title", "?")


def _episode(r):
    s = (r.get("series") or {}).get("title") or r.get("title", "?")
    e = r.get("episode") or {}
    return f"{s} S{e.get('seasonNumber', 0):02d}E{e.get('episodeNumber', 0):02d}" if e else s


def _album(r):
    return f"{(r.get('artist') or {}).get('artistName', '?')} - {(r.get('album') or {}).get('title', r.get('title', '?'))}"


# --- Transmission -------------------------------------------------------------------------------------------------

def transmission(base, key, user=None):
    url = base + "/transmission/rpc"
    auth = (user or "", key) if user else None
    body = {"method": "torrent-get", "arguments": {"fields": ["name", "percentDone", "rateDownload", "rateUpload",
                                                             "status", "error"]}}
    r = tls.request("POST", url, getattr(_ctx, "tls", None), json=body, auth=auth, timeout=4)
    if r.status_code == 409:
        r = tls.request("POST", url, getattr(_ctx, "tls", None), json=body, auth=auth, timeout=4,
                          headers={"X-Transmission-Session-Id": r.headers.get("X-Transmission-Session-Id", "")})
    r.raise_for_status()
    ts = r.json()["arguments"]["torrents"]
    down = [t for t in ts if t.get("status") == 4]
    stats = [_stat("Downloading", len(down)), _stat("Down", _rate(sum(t.get("rateDownload", 0) for t in ts))),
             _stat("Up", _rate(sum(t.get("rateUpload", 0) for t in ts))), _stat("Total", len(ts))]
    items = [_item(t["name"], _rate(t.get("rateDownload", 0)), round(t.get("percentDone", 0) * 100))
             for t in down[:ITEM_LIMIT]]
    try:
        token = {"X-Transmission-Session-Id": r.headers.get("X-Transmission-Session-Id", "") or r.request.headers.get("X-Transmission-Session-Id", "")}
        total = tls.request("POST", url, getattr(_ctx, "tls", None), json={"method": "session-stats"}, auth=auth, timeout=4,
                            headers=token).json()["arguments"]["cumulative-stats"]
        got, sent = total["downloadedBytes"], total["uploadedBytes"]
        stats += [_stat("Downloaded", f"{got / 1e9:.0f} GB"), _stat("Ratio", f"{sent / got:.2f}" if got else "-")]
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
        pass
    return stats, items


# --- Pi-hole (v6) -------------------------------------------------------------------------------------------------

def pihole(base, key, user=None):
    auth = _request("POST", base + "/api/auth", json={"password": key}).json()["session"]
    sid = auth["sid"]
    items = []
    try:
        s = _get(base + "/api/stats/summary", {"sid": sid})
        try:
            blocked = _get(base + "/api/stats/top_domains?blocked=true&count=4", {"sid": sid})
            clients = _get(base + "/api/stats/top_clients?count=4", {"sid": sid})
            items = [_item(d.get("domain", "?"), f"blocked {d.get('count', 0)}x") for d in blocked.get("domains", [])[:4]]
            items += [_item(c.get("name") or c.get("ip", "?"), f"{c.get('count', 0)} queries") for c in clients.get("clients", [])[:4]]
        except (requests.RequestException, ValueError, AttributeError):
            items = []
    finally:
        try:
            tls.request("DELETE", base + "/api/auth", getattr(_ctx, "tls", None), headers={"sid": sid}, timeout=3)
        except requests.RequestException:
            pass
    q = s.get("queries", {})
    return [_stat("Queries today", q.get("total", 0)), _stat("Blocked", f"{round(q.get('percent_blocked', 0))}%"),
            _stat("Domains on list", s.get("gravity", {}).get("domains_being_blocked", 0))], items


def vaultwarden(base, key, user=None):
    """Version, health and whether a newer release exists (no login needed)."""
    from labdash import updates
    _request("GET", base + "/alive")
    cur = str(_get(base + "/api/version"))      # /api/config shows the Bitwarden API version, not Vaultwarden's
    try:
        latest = updates.latest_release("dani-garcia/vaultwarden")
    except (requests.RequestException, ValueError, KeyError):
        latest = None
    behind = bool(latest and updates.parse(latest) > updates.parse(cur))
    stats = [_stat("Version", cur), _stat("Latest", latest or "?"), _stat("Status", "update available" if behind else "up to date")]
    return stats, []


def tailscale(base, key, user=None):
    """Devices of the tailnet: how many are online, which have been silent for long, which keys expire soon."""
    data = _get(base + "/api/v2/tailnet/-/devices", {"Authorization": "Bearer " + key})
    now = time.time()
    online, stale, expiring = 0, [], []
    for d in data.get("devices", []):
        seen = d.get("lastSeen") or ""
        try:
            age = now - time.mktime(time.strptime(seen[:19], "%Y-%m-%dT%H:%M:%S")) + time.timezone
        except ValueError:
            age = 0
        if d.get("connectedToControl") or age < 300:
            online += 1
        elif age > 30 * 86400:
            stale.append(_item(d.get("hostname") or d.get("name", "?"), f"not seen for {int(age // 86400)} days"))
        exp = d.get("expires") or ""
        if exp and not d.get("keyExpiryDisabled"):
            try:
                left = time.mktime(time.strptime(exp[:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone - now
            except ValueError:
                continue
            if left < 14 * 86400:
                expiring.append(_item(d.get("hostname") or d.get("name", "?"), f"key expires in {max(0, int(left // 86400))} days"))
    stats = [_stat("Devices", len(data.get("devices", []))), _stat("Online", online),
             _stat("Silent > 30 d", len(stale)), _stat("Key expiring", len(expiring))]
    return stats, (expiring + stale)[:ITEM_LIMIT]


def immich(base, key, user=None):
    """Photos, videos and disk use of an Immich server (needs an admin API key)."""
    h = {"x-api-key": key, "Accept": "application/json"}
    st = _get(base + "/api/server/statistics", h)
    disk = _get(base + "/api/server/storage", h)
    stats = [_stat("Photos", st.get("photos", 0)), _stat("Videos", st.get("videos", 0)),
             _stat("Library", f"{st.get('usage', 0) / 1e9:.0f} GB"), _stat("Disk used", f"{disk.get('diskUsagePercentage', 0):.0f}%")]
    users = sorted(st.get("usageByUser") or [], key=lambda u: u.get("usage", 0), reverse=True)
    return stats, [_item(u.get("userName") or "?", f"{u.get('photos', 0)} photos, {u.get('videos', 0)} videos, {u.get('usage', 0) / 1e9:.1f} GB") for u in users[:ITEM_LIMIT]]


def homeassistant(base, key, user=None):
    """Entities that are unavailable (a dead battery or a lost Zigbee device shows up here first)."""
    states = _get(base + "/api/states", {"Authorization": "Bearer " + key}, timeout=8)
    down = [s for s in states if s.get("state") == "unavailable"]
    kind = lambda s: str(s.get("entity_id", "")).split(".")[0]
    attr = lambda s, k: (s.get("attributes") or {}).get(k)
    name = lambda s: attr(s, "friendly_name") or s.get("entity_id", "?")
    lights = sum(1 for s in states if kind(s) == "light" and s.get("state") == "on")
    stats = [_stat("Entities", len(states)), _stat("Unavailable", len(down)), _stat("Lights on", lights)]
    persons = [s for s in states if kind(s) == "person"]
    if persons:
        stats.append(_stat("Home", f"{sum(1 for s in persons if s.get('state') == 'home')} / {len(persons)}"))
    updates = [s for s in states if kind(s) == "update" and s.get("state") == "on"]
    if any(kind(s) == "update" for s in states):
        stats.append(_stat("Updates", len(updates)))
    low, temps = [], []
    for s in states:
        cls = attr(s, "device_class")
        if kind(s) != "sensor" or cls not in ("battery", "temperature"):
            continue
        try:
            value = float(s.get("state"))
        except (TypeError, ValueError):
            continue
        if cls == "battery" and value < 20:
            low.append(_item(name(s), f"battery {value:.0f}%"))
        elif cls == "temperature":
            temps.append(_item(name(s), f"{value:.1f} {attr(s, 'unit_of_measurement') or ''}".strip()))
    openings = [s for s in states if kind(s) == "binary_sensor" and attr(s, "device_class") in ("door", "window", "opening", "garage_door")]
    if openings:
        stats.append(_stat("Open", sum(1 for s in openings if s.get("state") == "on")))
    motion = [s for s in states if kind(s) == "binary_sensor" and attr(s, "device_class") in ("motion", "occupancy")]
    if motion:
        stats.append(_stat("Motion now", sum(1 for s in motion if s.get("state") == "on")))
    meters = []
    for s in states:
        if kind(s) == "sensor" and attr(s, "device_class") in ("power", "energy", "gas", "water"):
            try:
                value = float(s.get("state"))
            except (TypeError, ValueError):
                continue
            meters.append((attr(s, "device_class") != "power", -value, _item(name(s), f"{value:g} {attr(s, 'unit_of_measurement') or ''}".strip())))
    opened = [_item(name(s), "open") for s in openings if s.get("state") == "on"]
    items = opened[:3] + [m[2] for m in sorted(meters, key=lambda m: m[:2])[:4]]
    items += low[:3] + [_item(name(s), "update waiting") for s in updates[:2]] + temps[:3]
    items += [_item(name(s), "unavailable") for s in down]
    return stats, items[:14]


_gh_cache = {}


def github(base, key, user=None):
    """Open pull requests and the state of the latest CI run on the default branch, for the repositories in ``user``
    (comma separated ``owner/name``). Needs a token: the search API allows too few anonymous calls."""
    if not key:
        raise ValueError("a token is needed")
    repos = [r.strip() for r in str(user or "").split(",") if "/" in r]
    hit = _gh_cache.get((base, tuple(repos)))
    if hit and time.time() - hit[0] < 240:
        return hit[1]
    h = {"Authorization": "Bearer " + key, "Accept": "application/vnd.github+json"}
    prs_total, failing, items = 0, 0, []
    vulns, readable = 0, False
    for r in repos[:8]:
        q = _get(base + f"/search/issues?q=repo:{r}+type:pr+state:open&per_page=1", h).get("total_count", 0)
        runs = _get(base + f"/repos/{r}/actions/runs?per_page=1&status=completed", h).get("workflow_runs", [])
        ci = runs[0].get("conclusion") if runs else None
        prs_total += q
        failing += ci == "failure"
        text = f"{q} open PR(s) \u00b7 CI " + ("green" if ci == "success" else ci or "no runs")
        try:  # needs "Dependabot alerts: read" on the token and alerts switched on; without that the card stays as it was
            found = _get(base + f"/repos/{r}/dependabot/alerts?state=open&per_page=100", h)
            if not isinstance(found, list):
                raise ValueError("not a list of alerts")
            readable = True
            vulns += len(found)
            if found:
                text += f" \u00b7 {len(found)} security alert(s)"
        except Exception:
            pass
        items.append(_item(r, text))
    stats = [_stat("Open PRs", prs_total), _stat("CI failing", failing), _stat("Repos", len(repos))]
    if readable:
        stats.append(_stat("Security alerts", vulns))
    result = (stats, items)
    _gh_cache[(base, tuple(repos))] = (time.time(), result)
    return result


def minecraft(base, key, user=None):
    """Players online on a Minecraft server (server list ping, no login). ``url`` is ``http://host:port``."""
    from urllib.parse import urlsplit
    from labdash import minecraft as mc
    u = urlsplit(base)
    st = mc.status(u.hostname, u.port or 25565)
    players = st.get("players") or {}
    ver = (st.get("version") or {}).get("name", "?")
    stats = [_stat("Players", f"{players.get('online', 0)} / {players.get('max', 0)}"), _stat("Version", ver)]
    # Velocity and other proxies put their MOTD lines in the player sample; real names have no colour codes
    names = [p.get("name", "?") for p in (players.get("sample") or []) if "\u00a7" not in str(p.get("name", ""))]
    return stats, [_item(n) for n in names[:ITEM_LIMIT]]


TYPES = {
    "immich": immich,
    "homeassistant": homeassistant,
    "github": github,
    "minecraft": minecraft,
    "vaultwarden": vaultwarden,
    "tailscale": tailscale,
    "jellyfin": jellyfin,
    "seerr": seerr,
    "sonarr": _arr("v3", _episode, "includeSeries=true&includeEpisode=true"),
    "radarr": _arr("v3", _movie, "includeMovie=true"),
    "lidarr": _arr("v1", _album, "includeArtist=true&includeAlbum=true"),
    "transmission": transmission,
    "pihole": pihole,
}
ACTIONS = {"jellyfin": {"scan": ("Scan library", jellyfin_scan)}}


class Widgets:
    """Poll the configured widgets on a fixed interval and cache the results."""

    def __init__(self, widgets, interval=60):
        self.widgets = [w for w in (widgets or []) if isinstance(w, dict) and (
            w.get("type") in TYPES and w.get("url") and (not w.get("key_env") or os.environ.get(w["key_env"])))]   # hidden until its secret is set
        self.interval = interval
        self.results = []
        self._lock = threading.Lock()

    def start(self):
        if self.widgets:
            threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            self.refresh()
            time.sleep(self.interval)

    @staticmethod
    def _key(w):
        env = w.get("key_env")
        return os.environ.get(env, "") if env else (w.get("key") or "")

    def _one(self, w):
        base = w["url"].rstrip("/")
        res = {"name": w.get("name") or w["type"], "type": w["type"], "link": safe_url(w.get("link") or base),
               "ok": False, "stats": [], "items": [],
               "actions": [{"id": k, "label": v[0]} for k, v in ACTIONS.get(w["type"], {}).items()]}
        if w.get("expected_off"):
            res["off"] = True
        _ctx.tls = w.get("tls")
        try:
            res["stats"], res["items"] = TYPES[w["type"]](base, self._key(w), w.get("user"))
            res["ok"] = True
        except (requests.RequestException, OSError, ValueError, KeyError, TypeError):
            pass
        return res

    def refresh(self):
        if not self.widgets:
            return
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(self._one, self.widgets))
        with self._lock:
            self.results = results

    def get(self):
        with self._lock:
            return list(self.results)

    def run_action(self, name, action):
        """Run a quick action (for example a Jellyfin library scan). Returns False for unknown widget/action."""
        for w in self.widgets:
            if (w.get("name") or w["type"]) == name and action in ACTIONS.get(w["type"], {}):
                _ctx.tls = w.get("tls")
                ACTIONS[w["type"]][action][1](w["url"].rstrip("/"), self._key(w), w.get("user"))
                return True
        return False
