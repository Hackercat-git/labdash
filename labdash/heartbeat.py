"""Heartbeats (dead-man's switch): scheduled jobs report that they ran, and silence raises an alert.

Configure ``heartbeats: [{name, every_minutes, grace_minutes, link?}]`` and set the token in the environment variable
named by ``heartbeat_token_env``. A job reports with ``curl -fsS -X POST -H "X-Token: $TOKEN" https://dash/api/heartbeat/<name>``
(add ``?status=fail`` when the job itself failed). The token is only accepted in a header, never in the URL.

States: ``ok`` (reported in time), ``waiting`` (never reported yet), ``late`` (silent for longer than
every + grace), ``failed`` (the last report said the job failed).
"""
import hmac
import json
import os
import re
import threading
import time

NAME = re.compile(r"^[A-Za-z0-9._-]{1,60}$")


class Heartbeats:
    def __init__(self, entries, path=None, token="", now=None):
        self.entries = []
        for e in entries or []:
            if isinstance(e, dict) and NAME.match(str(e.get("name", ""))):
                self.entries.append({"name": e["name"], "every": max(1, int(e.get("every_minutes", 1440))) * 60,
                                     "grace": max(0, int(e.get("grace_minutes", 30))) * 60, "link": e.get("link")})
        self.path = path
        self.token = token or ""
        self.started = int(now or time.time())
        self._lock = threading.Lock()
        self.state = {}
        if path:
            try:
                with open(path, encoding="utf-8") as f:
                    self.state = {k: v for k, v in json.load(f).items() if isinstance(v, dict)}
            except (OSError, ValueError, AttributeError):
                pass

    @property
    def enabled(self):
        return bool(self.entries) and bool(self.token)

    def token_ok(self, given):
        return bool(self.token) and hmac.compare_digest(str(given or "").encode(), self.token.encode())

    def _save(self):
        if not self.path:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.state, f)
        os.replace(tmp, self.path)

    def ping(self, name, ok=True, note="", now=None):
        """Record a report. Returns False for a name that is not configured."""
        if not any(e["name"] == name for e in self.entries):
            return False
        with self._lock:
            self.state[name] = {"last": int(now or time.time()), "ok": bool(ok), "note": str(note)[:120]}
            self._save()
        return True

    def status(self, now=None):
        now = int(now or time.time())
        out = []
        with self._lock:
            for e in self.entries:
                s = self.state.get(e["name"])
                limit = e["every"] + e["grace"]
                if s is None:
                    state = "late" if now - self.started > limit else "waiting"
                    last = None
                elif not s["ok"]:
                    state, last = "failed", s["last"]
                else:
                    state, last = ("late" if now - s["last"] > limit else "ok"), s["last"]
                out.append({"name": e["name"], "state": state, "last": last, "every_minutes": e["every"] // 60,
                            "note": (s or {}).get("note", ""), "link": e.get("link")})
        return out
