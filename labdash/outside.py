"""The Outside tab: weather, rain, air quality, sun and moon, Dutch holidays, news, security news, service status and exchange rates.

Everything comes from public sources that need no account or key (Open-Meteo, Frankfurter, Atlassian status pages and RSS feeds).
Nothing about you is sent except the coordinates you configured. Each source is fetched on its own timer-free loop and cached; a
source that fails is reported and never hides the others. Fetching goes through injectable functions, so the tests never touch the network.

Configuration (``outside:`` in config.yaml), everything optional::

    outside:
      enabled: true
      place: Amsterdam
      lat: 52.37
      lon: 4.90
      interval_minutes: 15
      news:      [{name: NOS, url: "https://feeds.nos.nl/nosnieuwsalgemeen"}]
      security:  [{name: Security.nl, url: "https://www.security.nl/rss/headlines.xml"}]
      status:    [{name: GitHub, url: "https://www.githubstatus.com/api/v2/status.json"}]
      currencies: [USD, GBP]
      countdowns: [{name: Summer holiday, date: "2027-07-10"}]
"""
import datetime
import math
import re
import threading
import time
import xml.etree.ElementTree as ET

import requests

UA = {"User-Agent": "labdash"}
MAX_BYTES = 600_000
WEATHER = "https://api.open-meteo.com/v1/forecast"
AIR = "https://air-quality-api.open-meteo.com/v1/air-quality"
MONEY = "https://api.frankfurter.app/latest"
CURRENCY = re.compile(r"^[A-Z]{3}$")
DEFAULT_NEWS = [{"name": "NOS", "url": "https://feeds.nos.nl/nosnieuwsalgemeen"},
                {"name": "Tweakers", "url": "https://tweakers.net/feeds/nieuws.xml"}]
DEFAULT_SECURITY = [{"name": "Security.nl", "url": "https://www.security.nl/rss/headlines.xml"},
                    {"name": "BleepingComputer", "url": "https://www.bleepingcomputer.com/feed/"},
                    {"name": "The Hacker News", "url": "https://feeds.feedburner.com/TheHackersNews"}]
WARNINGS = "https://feeds.meteoalarm.org/feeds/meteoalarm-legacy-atom-netherlands"
BIG_BYTES = 3_000_000       # calendars and the warning feed are larger than a news feed
DEFAULT_STATUS = [{"name": "GitHub", "url": "https://www.githubstatus.com/api/v2/status.json"},
                  {"name": "Discord", "url": "https://discordstatus.com/api/v2/status.json"},
                  {"name": "Cloudflare", "url": "https://www.cloudflarestatus.com/api/v2/status.json"}]
# WMO weather codes as Open-Meteo reports them
CODES = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "rime fog", 51: "light drizzle", 53: "drizzle", 55: "heavy drizzle",
         56: "freezing drizzle", 57: "freezing drizzle", 61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "freezing rain",
         71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains", 80: "light showers", 81: "showers", 82: "heavy showers",
         85: "snow showers", 86: "heavy snow showers", 95: "thunderstorm", 96: "thunderstorm with hail", 99: "thunderstorm with hail"}


def safe_url(u):
    """Only http(s) links are ever shown as a link; anything else (javascript:, data:) becomes empty."""
    u = str(u or "").strip()
    return u if re.match(r"^https?://[^\s<>\"']+$", u) else ""


def clean(text, n=140):
    """Plain text from a feed field: no tags, no entities left over, one line."""
    t = re.sub(r"<[^>]*>", " ", str(text or ""))
    t = t.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&#39;", "'").replace("&nbsp;", " ")
    return re.sub(r"\s+", " ", t).strip()[:n]


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def parse_feed(xml_text, limit=5):
    """RSS 2.0 or Atom -> ``[{title, url, ts}]``. A document with a DOCTYPE or entities is refused (entity expansion attacks)."""
    if not isinstance(xml_text, str) or len(xml_text) > MAX_BYTES or re.search(r"<!(DOCTYPE|ENTITY)", xml_text, re.I):
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    out = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        title, link, when = "", "", ""
        for c in el:
            n = _local(c.tag)
            if n == "title":
                title = clean("".join(c.itertext()))
            elif n == "link":
                link = safe_url(c.get("href") or c.text)
            elif n in ("pubDate", "published", "updated", "date") and not when:
                when = (c.text or "").strip()
        if title:
            out.append({"title": title, "url": link, "ts": _date(when)})
        if len(out) >= limit:
            break
    return out


def _date(text):
    """Unix time of an RSS (RFC 822) or Atom (ISO 8601) date, or 0."""
    t = str(text or "").strip()
    if not t:
        return 0
    try:
        from email.utils import parsedate_to_datetime
        return int(parsedate_to_datetime(t).timestamp())
    except (TypeError, ValueError, IndexError):
        pass
    try:
        d = datetime.datetime.fromisoformat(t.replace("Z", "+00:00"))
        return int((d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)).timestamp())
    except ValueError:
        return 0


def parse_warnings(xml_text, area, now=None):
    """MeteoAlarm Atom feed -> the warnings for ``area`` that have not expired, one per event and severity."""
    if not isinstance(xml_text, str) or len(xml_text) > BIG_BYTES or re.search(r"<!(DOCTYPE|ENTITY)", xml_text, re.I):
        raise ValueError("bad feed")
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        raise ValueError("bad feed")
    now = now or time.time()
    found = {}
    for el in root.iter():
        if _local(el.tag) != "entry":
            continue
        f = {_local(c.tag): clean("".join(c.itertext()), 80) for c in el}
        if area.lower() not in f.get("areaDesc", "").lower() or _date(f.get("expires")) < now or f.get("message_type") == "Cancel":
            continue
        key = (f.get("event", ""), f.get("severity", ""))
        item = {"event": key[0], "severity": key[1], "from": _date(f.get("onset")), "until": _date(f.get("expires"))}
        old = found.get(key)
        if old:
            item["from"], item["until"] = min(item["from"], old["from"]), max(item["until"], old["until"])
        found[key] = item
    return sorted(found.values(), key=lambda w: w["from"])[:8]


def _ics_date(value):
    m = re.match(r"(\d{4})(\d{2})(\d{2})(?:T(\d{2})(\d{2})(\d{2})(Z?))?$", value.strip())
    if not m:
        return None, ""
    y, mo, d = int(m[1]), int(m[2]), int(m[3])
    try:
        if m[4] is None:
            return datetime.date(y, mo, d), ""
        when = datetime.datetime(y, mo, d, int(m[4]), int(m[5]))
    except ValueError:
        return None, ""
    if m[7]:
        when = when.replace(tzinfo=datetime.timezone.utc).astimezone()
    return when.date(), when.strftime("%H:%M")


def parse_ics(text, today=None, days=60, limit=20):
    """Upcoming events of an iCalendar file. Repeats: daily, weekly and yearly (with INTERVAL and UNTIL); other rules show the first date only."""
    if not isinstance(text, str) or len(text) > BIG_BYTES or "BEGIN:VCALENDAR" not in text[:2000]:
        raise ValueError("not a calendar")
    today = today or datetime.date.today()
    end = today + datetime.timedelta(days=days)
    out, event = [], None
    for line in re.sub(r"\r?\n[ \t]", "", text).splitlines():
        if line == "BEGIN:VEVENT":
            event = {}
        elif line == "END:VEVENT" and event is not None:
            start, clock = _ics_date(event.get("DTSTART", ""))
            title = clean(event.get("SUMMARY", "").replace("\\,", ",").replace("\\;", ";").replace("\\n", " "), 100)
            if start and title and event.get("STATUS") != "CANCELLED":
                for day in _repeats(start, event.get("RRULE", ""), today, end):
                    out.append({"title": title, "date": day.isoformat(), "time": clock, "days": (day - today).days})
            event = None
        elif event is not None and ":" in line:
            key, value = line.split(":", 1)
            event.setdefault(key.split(";")[0].upper(), value)
    return sorted(out, key=lambda e: (e["date"], e["time"]))[:limit]


def _repeats(start, rule, today, end):
    parts = dict(p.split("=", 1) for p in rule.split(";") if "=" in p)
    freq = parts.get("FREQ")
    try:
        step = max(1, int(parts.get("INTERVAL", 1)))
    except ValueError:
        step = 1
    until = _ics_date(parts["UNTIL"])[0] if "UNTIL" in parts else None
    last = min(end, until) if until else end
    if freq == "YEARLY":
        found = []
        for year in range(today.year, end.year + 1):
            if year >= start.year and (year - start.year) % step == 0:
                try:
                    found.append(start.replace(year=year))
                except ValueError:
                    pass
    elif freq in ("DAILY", "WEEKLY"):
        gap = step * (7 if freq == "WEEKLY" else 1)
        skip = max(0, -(-(today - start).days // gap))
        first = start + datetime.timedelta(days=skip * gap)
        found = [first + datetime.timedelta(days=i * gap) for i in range(max(0, (last - first).days // gap + 1))]
    else:
        found = [start]
    return [d for d in found if today <= d <= last]


def moon(now=None):
    """Moon phase from the mean synodic month: name and percent lit. Good to within a day, which is plenty for a dashboard."""
    now = now or time.time()
    age = ((now - 947182440) / 86400.0) % 29.530588853      # new moon of 6 Jan 2000, 18:14 UTC
    names = ["new moon", "waxing crescent", "first quarter", "waxing gibbous", "full moon", "waning gibbous", "last quarter", "waning crescent"]
    return {"name": names[int((age / 29.530588853) * 8 + 0.5) % 8], "lit": round(50 * (1 - math.cos(2 * math.pi * age / 29.530588853)))}


def easter(year):
    """Easter Sunday (Gregorian), the anonymous algorithm."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return datetime.date(year, month, day + 1)


def holidays(today=None, count=5, extra=None):
    """The next Dutch public holidays plus your own countdowns -> ``[{name, date, days}]``, soonest first."""
    today = today or datetime.date.today()
    found = []
    for y in (today.year, today.year + 1):
        e = easter(y)
        king = datetime.date(y, 4, 27)
        if king.weekday() == 6:
            king = datetime.date(y, 4, 26)
        found += [("New Year's Day", datetime.date(y, 1, 1)), ("Good Friday", e - datetime.timedelta(days=2)), ("Easter Sunday", e),
                  ("Easter Monday", e + datetime.timedelta(days=1)), ("King's Day", king), ("Liberation Day", datetime.date(y, 5, 5)),
                  ("Ascension Day", e + datetime.timedelta(days=39)), ("Whit Sunday", e + datetime.timedelta(days=49)),
                  ("Whit Monday", e + datetime.timedelta(days=50)), ("Christmas Day", datetime.date(y, 12, 25)),
                  ("Boxing Day", datetime.date(y, 12, 26)), ("New Year's Eve", datetime.date(y, 12, 31))]
    for c in extra or []:
        try:
            found.append((str(c["name"])[:40], datetime.date.fromisoformat(str(c["date"])[:10])))
        except (KeyError, ValueError, TypeError):
            continue
    upcoming = sorted((d, n) for n, d in found if d >= today)[:count]
    return [{"name": n, "date": d.isoformat(), "days": (d - today).days} for d, n in upcoming]


def parse_weather(w, a=None):
    """Open-Meteo answers -> what the tab shows. Missing fields become None, never an error."""
    cur, daily, mini = w.get("current") or {}, w.get("daily") or {}, w.get("minutely_15") or {}
    days = []
    for i, d in enumerate(daily.get("time") or []):
        def at(k, i=i):
            v = (daily.get(k) or [])
            return v[i] if i < len(v) else None
        days.append({"date": str(d)[:10], "text": CODES.get(at("weather_code"), "?"), "max": at("temperature_2m_max"), "min": at("temperature_2m_min"),
                     "rain": at("precipitation_sum"), "uv": at("uv_index_max"), "sunrise": str(at("sunrise") or "")[11:16], "sunset": str(at("sunset") or "")[11:16]})
    rain = [x for x in (mini.get("precipitation") or []) if isinstance(x, (int, float))][:8]
    out = {"now": {"temp": cur.get("temperature_2m"), "feels": cur.get("apparent_temperature"), "text": CODES.get(cur.get("weather_code"), "?"),
                   "wind": cur.get("wind_speed_10m"), "rain": cur.get("precipitation")},
           "days": days[:7], "rain_soon": round(sum(rain), 1) if rain else None}
    if a:
        c = a.get("current") or {}
        pollen = {k.replace("_pollen", ""): c.get(k) for k in ("alder_pollen", "birch_pollen", "grass_pollen") if isinstance(c.get(k), (int, float)) and c.get(k) > 0}
        out["air"] = {"aqi": c.get("european_aqi"), "pm25": c.get("pm2_5"), "pm10": c.get("pm10"), "pollen": pollen}
    return out


def status_view(d):
    """An Atlassian statuspage ``/api/v2/status.json`` -> ``{indicator, text}``."""
    s = (d or {}).get("status") or {}
    ind = str(s.get("indicator", "")).lower()
    return {"indicator": ind if ind in ("none", "minor", "major", "critical", "maintenance") else "unknown", "text": clean(s.get("description"), 80)}


class Outside:
    def __init__(self, cfg, get_json=None, get_text=None):
        cfg = cfg or {}
        self.enabled = bool(cfg.get("enabled"))
        self.place = str(cfg.get("place") or "")[:40]
        self.lat, self.lon = _coord(cfg.get("lat"), 90), _coord(cfg.get("lon"), 180)
        self.interval = max(5, float(cfg.get("interval_minutes", 15))) * 60
        self.news = _sources(cfg.get("news"), DEFAULT_NEWS)
        self.security = _sources(cfg.get("security"), DEFAULT_SECURITY)
        self.status = _sources(cfg.get("status"), DEFAULT_STATUS)
        self.currencies = [c for c in (str(x).upper() for x in cfg.get("currencies") or ["USD", "GBP"]) if CURRENCY.match(c)][:5]
        self.countdowns = [c for c in cfg.get("countdowns") or [] if isinstance(c, dict)][:10]
        self.incidents = _sources(cfg.get("incidents"), [])
        self.calendars = _sources(cfg.get("calendars"), [])
        self.area = str(cfg.get("warnings_area") or "")[:40]
        self.get_json = get_json or _http_json
        self.get_text = get_text or _http_text
        self.data = {}
        self.errors = {}
        self.ts = 0
        self.lock = threading.Lock()
        self.started = False

    def start(self):
        if self.enabled and not self.started:
            self.started = True
            threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            self.refresh()
            time.sleep(self.interval)

    def _try(self, key, fn):
        try:
            value = fn()
            with self.lock:
                self.data[key] = value
                self.errors.pop(key, None)
        except (requests.RequestException, ValueError, KeyError, TypeError) as e:
            with self.lock:
                self.errors[key] = f"{type(e).__name__}"[:40]

    def refresh(self):
        if self.lat is not None and self.lon is not None:
            def weather():
                common = {"latitude": self.lat, "longitude": self.lon, "timezone": "auto"}
                w = self.get_json(WEATHER, {**common, "current": "temperature_2m,apparent_temperature,precipitation,weather_code,wind_speed_10m",
                                            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,sunrise,sunset,uv_index_max",
                                            "minutely_15": "precipitation", "forecast_minutely_15": 8, "forecast_days": 7})
                try:
                    a = self.get_json(AIR, {**common, "current": "european_aqi,pm2_5,pm10,alder_pollen,birch_pollen,grass_pollen"})
                except (requests.RequestException, ValueError):
                    a = None
                return parse_weather(w, a)
            self._try("weather", weather)
        for group, sources in (("news", self.news), ("security", self.security)):
            for s in sources:
                self._try(f"{group}:{s['name']}", lambda s=s: parse_feed(self.get_text(s["url"]), s["limit"]))
        for s in self.incidents:
            self._try(f"incidents:{s['name']}", lambda s=s: parse_feed(self.get_text(s["url"]), s["limit"]))
        for s in self.calendars:
            self._try(f"calendar:{s['name']}", lambda s=s: parse_ics(self.get_text(s["url"])))
        if self.area:
            self._try("warnings", lambda: parse_warnings(self.get_text(WARNINGS), self.area))
        for s in self.status:
            self._try(f"status:{s['name']}", lambda s=s: status_view(self.get_json(s["url"], None)))
        if self.currencies:
            self._try("money", lambda: {k: v for k, v in (self.get_json(MONEY, {"from": "EUR", "to": ",".join(self.currencies)}).get("rates") or {}).items()
                                       if isinstance(v, (int, float))})
        self.ts = int(time.time())

    def get(self):
        """What the tab shows. Holidays and the moon are computed on the spot, so they are there even before the first fetch."""
        with self.lock:
            d, e = dict(self.data), dict(self.errors)
        pick = lambda p: [{"name": s["name"], "items": d.get(f"{p}:{s['name']}", []), "error": e.get(f"{p}:{s['name']}")}
                          for s in (self.news if p == "news" else self.security)]
        agenda = sorted(({**ev, "calendar": s["name"]} for s in self.calendars for ev in d.get(f"calendar:{s['name']}", [])),
                        key=lambda ev: (ev["date"], ev["time"]))[:15]
        return {"agenda": agenda, "agenda_errors": [s["name"] for s in self.calendars if e.get(f"calendar:{s['name']}")],
                "warnings": d.get("warnings"), "area": self.area,
                "incidents": [{"name": s["name"], "items": d.get(f"incidents:{s['name']}", []), "error": e.get(f"incidents:{s['name']}")} for s in self.incidents],
                "enabled": self.enabled, "place": self.place, "ts": self.ts, "weather": d.get("weather"), "weather_error": e.get("weather"),
                "moon": moon(), "holidays": holidays(extra=self.countdowns), "news": pick("news"), "security": pick("security"),
                "status": [{"name": s["name"], **(d.get(f"status:{s['name']}") or {"indicator": "unknown", "text": ""}), "error": e.get(f"status:{s['name']}")}
                           for s in self.status],
                "money": d.get("money"), "currencies": self.currencies}


def _coord(v, limit):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return round(v, 3) if abs(v) <= limit else None


def _sources(cfg, default):
    out = []
    for s in cfg if isinstance(cfg, list) else default:
        if isinstance(s, dict) and safe_url(s.get("url")).startswith("https://") and s.get("name"):
            out.append({"name": str(s["name"])[:30], "url": s["url"], "limit": max(1, min(10, int(s.get("limit", 5) or 5)))})
    return out[:8]


def _http_json(url, params=None):
    r = requests.get(url, params=params, headers=UA, timeout=10)
    r.raise_for_status()
    if len(r.content) > MAX_BYTES:
        raise ValueError("too big")
    return r.json()


def _http_text(url):
    r = requests.get(url, headers=UA, timeout=10)
    r.raise_for_status()
    if len(r.content) > BIG_BYTES:          # each parser applies its own, stricter limit
        raise ValueError("too big")
    if "charset" not in r.headers.get("Content-Type", "").lower():
        r.encoding = "utf-8"
    return r.text
