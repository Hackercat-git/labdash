"""Alert preferences that can be changed from the web UI: quiet hours, morning summary, bundling and mutes."""
import json
import os
import re
import threading
import time

DEFAULTS = {"quiet_start": "", "quiet_end": "", "summary_time": "", "bundle": True, "mutes": {}, "summary_sent": "", "weekly_sent": "", "monthly_sent": "",
            "restore_tested": 0, "restore_since": 0, "maintenance_until": 0}
CLOCK = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
KEY = re.compile(r"^(app|guest|svc):.{1,100}$")


class AlertSettings:
    def __init__(self, path=None, defaults=None):
        self.path = path
        self._lock = threading.RLock()
        self.data = {**DEFAULTS, **{k: v for k, v in (defaults or {}).items() if k in DEFAULTS}, "mutes": {}}
        if path:
            try:
                with open(path, encoding="utf-8") as f:
                    self.data.update({k: v for k, v in json.load(f).items() if k in DEFAULTS})
            except (OSError, ValueError, AttributeError):
                pass

    def _save(self):
        if not self.path:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=1)
        os.replace(tmp, self.path)

    def update(self, values):
        """Change quiet hours, summary time and bundling. Empty strings switch a feature off."""
        with self._lock:
            new = {}
            for key in ("quiet_start", "quiet_end", "summary_time"):
                if key in values:
                    v = str(values[key] or "")
                    if v and not CLOCK.match(v):
                        raise ValueError("times must look like 23:00")
                    new[key] = v
            if "bundle" in values:
                new["bundle"] = bool(values["bundle"])
            self.data.update(new)
            self._save()

    def set_maintenance(self, minutes, now=None):
        """Hold back all alerts for ``minutes`` (0 ends maintenance mode)."""
        minutes = max(0, min(int(minutes), 60 * 24))
        with self._lock:
            self.data["maintenance_until"] = int((now or time.time()) + minutes * 60) if minutes else 0
            self._save()

    def maintenance(self, now=None):
        """End timestamp while maintenance mode is on, otherwise 0."""
        until = self.data.get("maintenance_until") or 0
        return until if until > (now or time.time()) else 0

    def mute(self, key, minutes=0):
        """Mute alerts for ``key``; ``minutes`` of 0 means until it is switched off again."""
        if not KEY.match(str(key)):
            raise ValueError("unknown mute target")
        with self._lock:
            self.data["mutes"][key] = int(time.time() + minutes * 60) if minutes > 0 else 0
            self._save()

    def unmute(self, key):
        with self._lock:
            if self.data["mutes"].pop(key, None) is not None:
                self._save()

    def mutes(self):
        """Active mutes as {key: end timestamp, 0 = no end}; expired ones are dropped."""
        with self._lock:
            now = time.time()
            expired = [k for k, until in self.data["mutes"].items() if until and until <= now]
            for k in expired:
                del self.data["mutes"][k]
            if expired:
                self._save()
            return dict(self.data["mutes"])

    def muted(self, keys):
        active = self.mutes()
        return any(k in active for k in keys or ())

    def quiet(self, now=None):
        start, end = self.data["quiet_start"], self.data["quiet_end"]
        if not start or not end or start == end:
            return False
        clock = time.strftime("%H:%M", time.localtime(now))
        return start <= clock < end if start < end else clock >= start or clock < end

    def weekly_due(self, weekday, at, now=None):
        """True once per week on ``weekday`` (0 = Monday), within an hour after ``at`` (HH:MM)."""
        if not CLOCK.match(at or ""):
            return False
        t = time.localtime(now)
        today = time.strftime("%Y-%m-%d", t)
        late = t.tm_hour * 60 + t.tm_min - (int(at[:2]) * 60 + int(at[3:]))
        if t.tm_wday != weekday or self.data.get("weekly_sent") == today or not 0 <= late < 60:
            return False
        with self._lock:
            self.data["weekly_sent"] = today
            self._save()
        return True

    def monthly_due(self, day, at, now=None):
        """True once per month on day-of-month ``day`` (1-28), within an hour after ``at`` (HH:MM)."""
        if not CLOCK.match(at or "") or not 1 <= day <= 28:
            return False
        t = time.localtime(now)
        month = time.strftime("%Y-%m", t)
        late = t.tm_hour * 60 + t.tm_min - (int(at[:2]) * 60 + int(at[3:]))
        if t.tm_mday != day or self.data.get("monthly_sent") == month or not 0 <= late < 60:
            return False
        with self._lock:
            self.data["monthly_sent"] = month
            self._save()
        return True

    def summary_due(self, now=None):
        """True once per day, within an hour after the configured time."""
        at = self.data["summary_time"]
        if not at:
            return False
        t = time.localtime(now)
        today = time.strftime("%Y-%m-%d", t)
        late = t.tm_hour * 60 + t.tm_min - (int(at[:2]) * 60 + int(at[3:]))
        if self.data["summary_sent"] == today or not 0 <= late < 60:
            return False
        with self._lock:
            self.data["summary_sent"] = today
            self._save()
        return True

    def restore_tested(self, now=None):
        """Remember that a backup was restored successfully today."""
        with self._lock:
            self.data["restore_tested"] = int(now or time.time())
            self._save()

    def restore_age(self, now=None):
        """Days since the last restore test, counted from first use when none was ever recorded."""
        now = int(now or time.time())
        with self._lock:
            if not self.data["restore_since"]:
                self.data["restore_since"] = now
                self._save()
            return int((now - (self.data["restore_tested"] or self.data["restore_since"])) // 86400)

    def public(self):
        keys = ("quiet_start", "quiet_end", "summary_time", "bundle", "restore_tested")
        return {k: self.data[k] for k in keys} | {"mutes": self.mutes(), "maintenance_until": self.maintenance()}
