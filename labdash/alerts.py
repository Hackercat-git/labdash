"""Decides when a notification is sent, avoiding spam through thresholds and cooldowns."""
import re
import time

from labdash import runbooks, snooze
from labdash.backups import coverage
from labdash.alertsettings import KEY as MUTABLE, AlertSettings
from labdash.proxmox import disk_percent, mem_percent

RANK = {"info": 0, "ok": 1, "warn": 2, "bad": 3}
NO_ESCALATION = ("task",)            # one-off failures (a backup that failed) never become "still open"
DAYS = {"monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6}


def parse_dependencies(raw):
    """``[{root: 112, dependents: [Jellyfin, "*"]}]`` to ``{112: {"Jellyfin", "*"}}``; invalid entries are skipped."""
    out = {}
    for d in raw or []:
        try:
            root = int(d["root"])
        except (KeyError, TypeError, ValueError):
            continue
        names = {str(x) for x in (d.get("dependents") or []) if x}
        if names:
            out.setdefault(root, set()).update(names)
    return out


def _names(keys):
    """The readable names inside alert keys: ``app:Media|Jellyfin`` gives ``Jellyfin``, ``site:x`` gives ``x``."""
    return {k.split(":", 1)[-1].split("|")[-1] for k in keys}

BUNDLE_OVER = 3


class Alerts:
    def __init__(self, notifier, cfg, history=None, settings=None):
        a = (cfg or {}).get("alerts") or {}
        self.n = notifier
        self.history = history
        self.apps_ready = False
        self.settings = settings or AlertSettings()
        self.controllable = lambda guest_id: False   # set by the app when power actions are enabled
        self.batch = None
        self.held = []
        self.seen_tasks = None
        self.forecast_days = a.get("disk_forecast_days", 14)
        self.temp_limit = a.get("temp_celsius", 85)
        self.disk_life = a.get("disk_life_percent", 20)
        self.restore_days = a.get("restore_test_days", 30)
        self.runbook_rules = [r for r in (cfg or {}).get("runbooks") or [] if isinstance(r, dict)]
        self.snooze_url = None                          # set by the app: base URL + secret for snooze links
        self.snooze_secret = ""
        self.disk_temp = a.get("disk_temp_celsius", 60)
        self.snapshot_days = a.get("snapshot_days", 30)
        self.temp_rise = a.get("temp_rise_celsius", 10)
        self.ram = a.get("ram_percent", 90)
        self.disk = a.get("disk_percent", 90)
        self.backup_hours = a.get("backup_max_age_hours", 48)
        self.cert_days = a.get("cert_warn_days", 14)
        self.ignore = {int(x) for x in (a.get("ignore_guests") or [])}
        self.expected_stopped = {int(x) for x in (a.get("expected_stopped") or [])}
        self.ignore |= self.expected_stopped          # a guest that is meant to be off never triggers a stop alert
        self.backup_ignore = {int(x) for x in (a.get("backup_ignore") or [])}
        self.cooldown = a.get("cooldown_minutes", 360) * 60
        self.state = {}
        self.sent = {}
        self.counts = {}
        self.ready = False
        self.hosts_ready = False
        self.sites_ready = False
        self.beats_ready = False
        self.updates_ready = False
        self.dns_ready = False
        self.security_ready = False
        self.security_summary = lambda: None          # set by the app: counts for the weekly report
        self.swap_percent = a.get("swap_percent", 70)
        self.log_errors = a.get("log_errors_per_hour", 100)
        self.ssh_failed = a.get("ssh_failed_per_hour", 20)
        self.started = time.time()
        # escalation: a "bad" message whose problem is still open is repeated (default after 30 min, every 2 h, 3 times)
        self.escalate_after = a.get("escalate_minutes", 30) * 60
        self.escalate_every = a.get("escalate_repeat_minutes", 120) * 60
        self.escalate_max = a.get("escalate_max", 3)
        self.open_problems = {}
        # dependencies: when the root guest is stopped, alerts of the dependents are held back and named in one message
        self.deps = parse_dependencies((cfg or {}).get("dependencies"))
        self.suppressed = set()
        self.guest_names = {}
        self.weekly = (cfg or {}).get("weekly_report") or {}
        self.monthly = (cfg or {}).get("monthly_report") or {}
        h = (cfg or {}).get("autoheal")
        self.autoheal = h if isinstance(h, dict) else {}
        self.safe_active = lambda: None               # set by the app: the container a safe update is working on
        self.heal = None                              # set by the app: restart a guest (returns an error text or None)
        self.weekly_extra = lambda: {}                # set by the app: uptime, updates, jobs for the weekly report

    def send(self, title, text="", level="info", fields=None, ping=False, keys=(), critical=False, buttons=None):
        """Log the message and deliver it, unless it is muted. Quiet hours hold back everything that is not critical."""
        muted = self.settings.muted(keys) or bool(self.settings.maintenance()) or self._being_updated(keys)
        link = ""
        cause = None if level == "info" else self._dependency_cause(keys)
        if cause and level in ("bad", "warn"):
            self.suppressed.update(keys)
            title, muted = f"{title} (because {cause} is down)", True
        elif level == "ok" and any(k in self.suppressed for k in keys):
            self.suppressed.difference_update(keys)           # its problem was never sent, so neither is the recovery
            muted = True
        self._track(title, level, keys, muted)
        if level in ("bad", "warn"):
            hint = runbooks.lookup(title, self.runbook_rules)
            if hint:
                text = (text + "\n" if text else "") + "What now: " + hint
            mutable = [k for k in keys if MUTABLE.match(str(k))]          # only app, guest and service alerts can be muted
            if self.snooze_url and self.snooze_secret and mutable and not muted:
                link = "\nSnooze 4 h: " + self.snooze_url.rstrip("/") + "/snooze?t=" + snooze.make(self.snooze_secret, mutable)
        if self.history:
            self.history.add_event(title + (" (muted)" if muted and not cause else ""), text, level)
        if muted:
            return
        if not critical and self.settings.quiet():
            self.held.append((title, level))
            return
        message = (title, text + link, level, fields, ping, buttons)
        if self.batch is None:
            self._deliver(*message)
        else:
            self.batch.append(message)

    def _dependency_cause(self, keys):
        """Name of a stopped root guest that explains an alert for ``keys``, or None."""
        if not self.deps or not keys:
            return None
        names = _names(keys)
        for root, dependents in self.deps.items():
            if self.state.get(f"guest:{root}") is not False:
                continue
            if f"guest:{root}" in keys:
                continue
            if ("*" in dependents and any(k.startswith(("app:", "svc:")) for k in keys)) or names & dependents:
                return self.guest_names.get(root, f"guest {root}")
        return None

    def _track(self, title, level, keys, muted):
        """Remember open "bad" problems for escalation and forget them when their recovery message comes."""
        if not keys:
            return
        if level == "ok":
            for k in keys:
                self.open_problems.pop(k, None)
        elif level == "bad" and not muted and not keys[0].startswith(NO_ESCALATION):
            now = time.time()
            self.open_problems[keys[0]] = {"title": title, "since": now, "last": now, "n": 0}

    def escalate(self, now=None):
        """Repeat a message for problems that are still open, a limited number of times."""
        now = now or time.time()
        if self.settings.maintenance(now):
            return
        for key, p in list(self.open_problems.items()):
            if now - p["since"] > 86400 or p["n"] >= self.escalate_max:
                del self.open_problems[key]
                continue
            wait = self.escalate_after if p["n"] == 0 else self.escalate_every
            if now - p["last"] < wait or self.settings.muted((key,)) or self.settings.quiet(now):
                continue
            p["n"] += 1
            p["last"] = now
            mins = int((now - p["since"]) / 60)
            text = f"Open for {mins} min ({p['n']} of {self.escalate_max} reminders)."
            if self.history:
                self.history.add_event("Still unresolved: " + p["title"], text, "bad")
            self._deliver("Still unresolved: " + p["title"], text, "bad", None, p["n"] == 1, None)

    def _deliver(self, title, text, level, fields, ping, buttons):
        extra = {"buttons": buttons} if buttons else {}
        self.n.send(title, text, level, fields, ping, **extra)

    def begin(self):
        """Collect the messages of one check round so a large outage becomes a single message."""
        self.batch = []

    def flush(self):
        batch, self.batch = self.batch or [], None
        if self.settings.data["bundle"] and len(batch) > BUNDLE_OVER:
            level = max((m[2] for m in batch), key=lambda x: RANK.get(x, 0))
            self._deliver(f"{len(batch)} alerts", "\n".join(m[0] for m in batch)[:3000], level, None,
                          any(m[4] for m in batch), None)
        else:
            for m in batch:
                self._deliver(*m)

    def tick(self, summary, backups, apps=None, now=None):
        """Release messages held during quiet hours and send the morning summary."""
        if self.held and not self.settings.quiet(now):
            held, self.held = self.held, []
            level = max((m[1] for m in held), key=lambda x: RANK.get(x, 0))
            self._deliver(f"While it was quiet: {len(held)} alerts", "\n".join(m[0] for m in held)[:3000], level,
                          None, False, None)
        self.escalate(now)
        if summary and self.weekly.get("enabled") and self.settings.weekly_due(
                DAYS.get(str(self.weekly.get("day", "monday")).lower(), 0), str(self.weekly.get("time", "08:00")), now):
            self._deliver("Weekly report", self.weekly_text(summary, backups, apps, now), "info", None, False, None)
        if summary and self.monthly.get("enabled") and self.settings.monthly_due(
                int(self.monthly.get("day", 1)), str(self.monthly.get("time", "08:00")), now):
            self._deliver("Monthly report", self.monthly_text(summary, backups, apps, now), "info", None, False, None)
        if summary and self.settings.summary_due(now):
            self._deliver("Morning summary", self.summary_text(summary, backups, apps, now), "info", None, False, None)

    def summary_text(self, summary, backups, apps=None, now=None):
        now = now or time.time()
        guests = summary["guests"]
        lines = [f"Guests running: {sum(g['running'] for g in guests)}/{len(guests)}"]
        down = [a["name"] for a in apps or [] if not a["ok"]]
        lines.append("Apps down: " + (", ".join(down) if down else "none"))
        for n in summary["nodes"]:
            lines.append(f"{n['name']}: storage {disk_percent(n):.0f}%, RAM {mem_percent(n):.0f}%")
        if backups is not None:
            limit = now - self.backup_hours * 3600
            old = [g["name"] for g in guests if g["running"] and g["id"] not in self.backup_ignore
                   and (g["id"] not in backups or backups[g["id"]]["last"] < limit)]
            lines.append("Running guests without a recent backup: " + (", ".join(old) if old else "none"))
        if self.history:
            count = sum(1 for e in self.history.events() if e["t"] > now - 86400 and e["level"] in ("bad", "warn"))
            lines.append(f"Warnings in the last 24 h: {count}")
        return "\n".join(lines)[:3000]

    def weekly_text(self, summary, backups, apps=None, now=None):
        """The week in a few lines: uptime, incidents, changes, updates, jobs, backups and storage."""
        now = now or time.time()
        extra = self.weekly_extra() or {}
        lines = []
        low = sorted(((v.get("d7"), k) for k, v in (extra.get("uptime") or {}).items() if v.get("d7") is not None and v["d7"] < 100))
        lines.append("Uptime below 100% (7 days): " + (", ".join(f"{k.split(':', 1)[-1]} {p:g}%" for p, k in low[:6]) if low else "none"))
        events = [e for e in (self.history.events(1000) if self.history else []) if e["t"] > now - 7 * 86400]
        bad = sum(1 for e in events if e["level"] == "bad")
        warn = sum(1 for e in events if e["level"] == "warn")
        lines.append(f"Alerts: {bad} problems, {warn} warnings")
        if self.history:
            acts = [a for a in self.history.actions(500) if a["ts"] > now - 7 * 86400]
            lines.append(f"Actions from the dashboard: {len(acts)}" + (f" ({sum(1 for a in acts if not a['ok'])} failed)" if any(not a["ok"] for a in acts) else ""))
        behind = [u["name"] + " " + str(u.get("latest") or "") for u in extra.get("updates") or [] if u.get("behind")]
        lines.append("Updates available: " + (", ".join(behind) if behind else "none"))
        sec = self.security_summary()
        if sec:
            lines.append(f"Known vulnerabilities in your software: {sec['important']} important, {sec['kev']} actively exploited")
        jobs = [b["name"] for b in extra.get("beats") or [] if b.get("state") in ("late", "failed")]
        lines.append("Jobs not reporting: " + (", ".join(jobs) if jobs else "none"))
        lines.append(self.summary_text(summary, backups, apps, now))
        return "\n".join(lines)[:3000]

    def monthly_text(self, summary, backups, apps=None, now=None):
        """The last 30 days: uptime per service, incidents with how long they lasted, the noisiest alerts and changes."""
        now = now or time.time()
        extra = self.weekly_extra() or {}
        names = {a["id"]: a["name"] for a in apps or [] if a.get("id")}
        lines = []
        up = sorted(((v["d30"], k) for k, v in (extra.get("uptime") or {}).items() if v.get("d30") is not None))
        if up:
            lines.append("Uptime (30 days), lowest first: " + ", ".join(f"{names.get(k, k.split(':', 1)[-1])} {p:g}%" for p, k in up[:6]))
            lines.append(f"Services at 100%: {sum(1 for p, _ in up if p >= 100)} of {len(up)}")
        events = [e for e in (self.history.events(5000) if self.history else []) if e["t"] > now - 30 * 86400]
        down = {}
        incidents = []
        for e in sorted(events, key=lambda e: e["t"]):
            title = e["title"]
            if title.startswith(("App down: ", "Website down: ")):
                down.setdefault(title.split(": ", 1)[1], e["t"])
            elif title.startswith(("App recovered: ", "Website recovered: ")):
                who = title.split(": ", 1)[1]
                if who in down:
                    incidents.append((e["t"] - down.pop(who), who))
        lines.append(f"Outages: {len(incidents) + len(down)}" + (f", longest {max(incidents)[1]} for {max(incidents)[0] // 60} min" if incidents else "")
                     + (f", {len(down)} still open" if down else ""))
        noisy = {}
        for e in events:
            if e["level"] in ("bad", "warn"):
                key = re.sub(r"[:(].*$", "", e["title"]).strip()[:50]
                noisy[key] = noisy.get(key, 0) + 1
        if noisy:
            lines.append("Noisiest alerts: " + ", ".join(f"{k} x{n}" for k, n in sorted(noisy.items(), key=lambda kv: -kv[1])[:4]))
        lines.append(f"Alerts: {sum(1 for e in events if e['level'] == 'bad')} problems, {sum(1 for e in events if e['level'] == 'warn')} warnings")
        if self.history:
            acts = [a for a in self.history.actions(500) if a["ts"] > now - 30 * 86400]
            lines.append(f"Actions from the dashboard: {len(acts)}" + (f" ({sum(1 for a in acts if not a['ok'])} failed)" if any(not a["ok"] for a in acts) else ""))
        changes = [e["title"] for e in events if e["title"].startswith("Labdash updated")]
        lines.append(f"Labdash updates installed: {len(changes)}")
        sec = self.security_summary()
        if sec:
            lines.append(f"Known vulnerabilities now: {sec['important']} important, {sec['kev']} actively exploited")
        lines.append(self.summary_text(summary, backups, apps, now))
        return "\n".join(lines)[:3000]

    def _autoheal(self, a, fails, now=None):
        """Restart the guest of an app that stays down. Opt-in, dry run by default, never on protected guests,
        at most N restarts per guest per hour and not within 10 minutes of the previous one."""
        h = self.autoheal
        gid = a.get("guest")
        if not h.get("enabled") or not gid or fails < int(h.get("after_failures", 3)) or not self.heal or not self.controllable(gid):
            return
        if h.get("apps") and a["id"] not in h["apps"]:
            return
        now = now or time.time()
        dry = h.get("dry_run", True)
        key = f"heal:{gid}" + (":dry" if dry else "")       # a dry run never counts towards the limit of real restarts
        log = [t for t in self.state.get(key, []) if now - t < 3600]
        if log and now - log[-1] < (3600 if dry else 600):
            return
        name = self.guest_names.get(int(gid), gid) if str(gid).isdigit() else gid
        if not dry and len(log) >= int(h.get("max_per_hour", 2)):
            if self._cool(key + ":limit", 3600):
                self.send(f"Auto-heal gave up on {name}", f"{a['name']} is still down after {len(log)} restarts in the last hour.", "bad", ping=True, keys=self._app_keys(a))
            return
        log.append(now)
        self.state[key] = log
        if dry:
            self.send(f"Auto-heal would restart {name}", f"{a['name']} failed {fails} checks in a row. Dry run: nothing was done. "
                      "Set autoheal.dry_run: false to let Labdash restart it.", "info", keys=self._app_keys(a))
            return
        err = self.heal(int(gid))
        self.send(f"Auto-heal restarted {name}" if not err else f"Auto-heal could not restart {name}",
                  f"{a['name']} failed {fails} checks in a row." + (f" Error: {err}" if err else ""), "warn" if not err else "bad", keys=self._app_keys(a))

    def evaluate_tasks(self, failures):
        """Report backup tasks that failed since the previous check. The first call only records a baseline."""
        if failures is None:
            return
        if self.seen_tasks is None:
            self.seen_tasks = {f["upid"] for f in failures}
            return
        for f in failures:
            if f["upid"] not in self.seen_tasks:
                self.seen_tasks.add(f["upid"])
                keys = (f"guest:{f['guest']}",) if f.get("guest") else ()
                self.send(f"Backup failed: {f['target']}", f.get("reason") or f.get("status", ""), "bad", ping=True,
                          keys=keys)

    def evaluate_forecast(self, forecasts):
        for name, days in (forecasts or {}).items():
            if days is not None and days <= self.forecast_days and self._cool("forecast:" + name, 7 * 86400):
                self.send(f"Storage on {name} full in about {days} days", "Based on the growth of the last weeks.",
                          "warn")

    def evaluate_hardware(self, disks, temps):
        """Failing or worn disks (daily) and a processor that stays too hot for three checks."""
        for d in disks or []:
            key = f"smart:{d['node']}:{d['dev']}"
            if d["health"] not in ("PASSED", "OK", "UNKNOWN") and self._cool(key, 86400):
                self.send(f"Disk problem on {d['node']}: {d['dev']}", f"{d['model']}: SMART health {d['health']}.",
                          "bad", ping=True, critical=True)
            if d["life"] is not None and d["life"] <= self.disk_life and self._cool(key + ":life", 7 * 86400):
                self.send(f"Disk wearing out on {d['node']}: {d['dev']}", f"{d['model']}: {d['life']}% life left.",
                          "warn")
        for name, value in (temps or {}).items():
            key = "temp:" + name
            self.counts[key] = self.counts.get(key, 0) + 1 if value >= self.temp_limit else 0
            if self.counts[key] >= 3 and self._cool(key):
                self.send(f"{name} is hot: {value:.0f} C", f"Limit is {self.temp_limit} C.", "warn", ping=True)

    def evaluate_soc(self, soc, now=None):
        """A Wazuh agent that stays disconnected for 20 minutes (a reboot or update takes less) is a blind spot in the SOC."""
        now = now or time.time()
        if not soc or not soc.get("ts") or now - soc["ts"] > 1800:
            return
        for agent, n in (soc.get("queue_full") or {}).items():
            if n >= 50 and self._cool(f"soc-queue:{agent}", 24 * 3600):
                self.send(f"Wazuh agent queue is full on {agent}", f"{n} 'event queue is full' messages today, so events may be lost. "
                          "Usually a log source is too noisy: check the top Suricata rules in the Security section.", "warn")
        down = set((soc.get("agents") or {}).get("down") or [])
        down -= {self.guest_names.get(g) for g in self.expected_stopped}   # a container that is off on purpose has no agent to see
        since = self.__dict__.setdefault("_soc_down", {})
        for name in list(since):
            if name not in down:
                del since[name]
        if self.safe_active():
            return
        for name in sorted(down):
            first = since.setdefault(name, now)
            if now - first >= 1200 and self._cool(f"soc-agent:{name}", 6 * 3600):
                self.send(f"SOC cannot see {name}", f"The Wazuh agent on {name} has been disconnected for {int((now - first) / 60)} minutes, so nothing there is monitored. "
                          "Check the machine and run: systemctl restart wazuh-agent.", "warn")

    def evaluate_ops(self, ops, now=None):
        """A daily database dump that is missing or older than 26 hours, or a back-up disk that is nearly full."""
        now = now or time.time()
        if not ops or not ops.get("ts") or now - ops["ts"] > 7200:
            return
        for d in ops.get("dumps") or []:
            key = f"dump:{d['kind']}"
            if d.get("ts") is None:
                if self._cool(key, 24 * 3600):
                    self.send(f"No database dump found: {d['kind']}", "The daily dump has never run or the back-up disk is not mounted. "
                              "Run /usr/local/bin/pve-db-dumps.sh on the Proxmox host.", "bad", ping=True)
            elif now - d["ts"] > 26 * 3600 and self._cool(key, 24 * 3600):
                self.send(f"Database dump is old: {d['kind']}", f"The last dump is {int((now - d['ts']) / 3600)} hours old (should be under 26). "
                          "Check /var/log/pve-db-dumps.log on the Proxmox host.", "warn", ping=True)
        vw = ops.get("vw_failed")
        if vw and vw.get("n", 0) >= 5 and self._cool("vw-failed", 24 * 3600):
            ips = ", ".join(f"{x['ip']} ({x['n']}x)" for x in vw.get("ips") or [])
            self.send(f"Vaultwarden: {vw['n']} failed sign-ins in 24 hours", f"Most from: {ips or 'unknown'}. If this was not you, change the master password and check the admin panel.", "warn", ping=True)
        for p in ops.get("new_ports") or []:
            if self._cool(f"newport:{p['ct']}:{p['port']}", 7 * 86400):
                self.send(f"New open port on {p['name'] or p['ct']}: {p['port']}", f"Port {p['port']} started listening in container {p['ct']} in the last week. "
                          "Expected after an install or update; otherwise check what opened it.", "info")
        disk = ops.get("disk")
        if disk and disk.get("size"):
            free_pct = 100.0 * disk["free"] / disk["size"]
            days = disk.get("days_left")
            if (free_pct < 10 or (days is not None and days <= 14)) and self._cool("backupdisk", 3 * 86400):
                self.send("Back-up disk is nearly full", f"{free_pct:.0f}% free" + (f", full in about {days} days at the current growth" if days is not None else "")
                          + ". Prune old dumps or add space before the next back-up fails.", "warn", ping=free_pct < 5)

    def evaluate_widgets(self, widgets):
        """A Tailscale key that expires within a week: that device drops off the tailnet unless someone renews it."""
        for w in widgets or []:
            if w.get("type") != "tailscale" or not w.get("ok"):
                continue
            for it in w.get("items") or []:
                m = re.match(r"key expires in (\d+) days", str(it.get("sub", "")))
                if m and int(m.group(1)) <= 7 and self._cool(f"tskey:{it['title']}", 3 * 86400):
                    self.send(f"Tailscale key expires: {it['title']}", f"{m.group(1)} days left. Renew it on the device (tailscale up) or "
                              "disable key expiry for it in the Tailscale admin console.", "warn")

    def evaluate_house(self, widgets, outside=None):
        """Home Assistant: a battery that is nearly empty, and a door or window left open while rain is on its way."""
        weather = (outside or {}).get("weather") or {}
        for w in widgets or []:
            if w.get("type") != "homeassistant" or not w.get("ok"):
                continue
            opened = []
            for it in w.get("items") or []:
                m = re.match(r"battery (\d+)%", str(it.get("sub", "")))
                if m and int(m.group(1)) <= 15 and self._cool(f"battery:{it['title']}", 7 * 86400):
                    self.send(f"Battery nearly empty: {it['title']}", f"{m.group(1)}% left.", "warn")
                if it.get("sub") == "open":
                    opened.append(str(it["title"]))
            if opened and (weather.get("rain_soon") or 0) >= 0.5 and self._cool("rainopen", 3 * 3600):
                self.send("Rain is coming and something is open", ", ".join(opened), "warn")

    def evaluate_coverage(self, job_list, guests, now=None):
        """A running guest that no enabled backup job includes (new containers are easily forgotten)."""
        if job_list is None:
            return
        now = now or time.time()
        cover = coverage(job_list, [g["id"] for g in guests])
        loose = {g["id"]: g.get("name") for g in guests
                 if g.get("running") and not cover.get(g["id"]) and g["id"] not in self.backup_ignore | self.expected_stopped}
        since = self.state.setdefault("uncovered", {})
        for gid in [g for g in since if g not in loose]:
            del since[gid]
        for gid, name in loose.items():
            if now - since.setdefault(gid, now) >= 6 * 3600 and self._cool(f"uncovered:{gid}", 7 * 86400):
                self.send(f"No backup job for {name} ({gid})", "No enabled backup job includes this guest. Add it under Datacenter > Backup, "
                          "or list it in alerts.backup_ignore.", "warn", keys=(f"guest:{gid}",))

    def evaluate_crons(self, ops):
        """A cron job on the host that ended with an error (recorded by install/labdash-run.sh), and a Minecraft world
        that changed more than three hours after its last backup."""
        for w in (ops or {}).get("worlds") or []:
            changed, saved = w.get("changed_ts"), w.get("backup_ts")
            if changed and saved and changed - saved > 3 * 3600 and self._cool(f"world:{w['ct']}", 24 * 3600):
                self.send("Minecraft world backup is behind", f"CT {w['ct']}: the world changed {int((changed - saved) // 3600)} hours after "
                          "the last backup. Check mc-backup.timer in that container.", "warn", keys=(f"guest:{w['ct']}",))
        for c in (ops or {}).get("crons") or []:
            if c.get("rc") and self._cool(f"cron:{c['name']}", 24 * 3600):
                self.send(f"Cron job failed: {c['name']}", f"It ended with exit code {c['rc']}. Run it by hand on the Proxmox host and look at its log.", "warn")

    def evaluate_health(self, health, now=None):
        """The daily hardware facts: SMART detail, processes on old libraries, an old kernel and forgotten snapshots."""
        if not health or not health.get("ts"):
            return
        now = now or time.time()
        for s in health.get("smart") or []:
            key = f"smartx:{s['dev']}"
            before = self.state.get(key)
            self.state[key] = s["realloc"]
            if s["pending"] and self._cool(key + ":pending", 7 * 86400):
                self.send(f"Disk has unreadable sectors: {s['dev']}", f"{s['model']}: {s['pending']} sector(s) waiting for reallocation. "
                          "Back up what matters.", "bad", ping=True)
            elif before is not None and s["realloc"] > before:
                self.send(f"Disk is reallocating sectors: {s['dev']}", f"{s['model']}: {before} -> {s['realloc']} reallocated sectors.", "warn", ping=True)
            life = s.get("life")
            if life is not None and life <= 20 and self._cool(key + ":wear", 30 * 86400):
                written = f" {s['written_tb']:.0f} TB has been written." if s.get("written_tb") else ""
                self.send(f"SSD is wearing out: {s['dev']} has {life:.0f}% life left", f"{s['model']}.{written} Plan a replacement and keep the back-ups current.",
                          "bad" if life <= 10 else "warn", ping=life <= 10)
            if s["temp"] is not None and s["temp"] >= self.disk_temp and self._cool(key + ":temp", 86400):
                self.send(f"Disk is hot: {s['dev']} {s['temp']} C", f"{s['model']}. Limit is {self.disk_temp} C.", "warn")
        for gid, n in (health.get("restart") or {}).items():
            if self._cool(f"restart:{gid}", 7 * 86400):
                name = self.guest_names.get(int(gid), gid) if str(gid).isdigit() else gid
                self.send(f"Restart needed: {name}", f"{n} process(es) still use libraries that were replaced by an update, so the "
                          "security fix is not active yet.", "info", keys=(f"guest:{gid}",) if str(gid).isdigit() else ())
        if health.get("kernel_stale") and self._cool("kernel", 7 * 86400):
            self.send("Reboot needed: the host runs an old kernel", "A newer kernel is installed but not running.", "info")
        old = [s for s in health.get("snapshots") or [] if now - s["ts"] > self.snapshot_days * 86400]
        if old and self._cool("snapshots", 7 * 86400):
            names = ", ".join(f"{self.guest_names.get(int(s['id']), s['id']) if s['id'].isdigit() else s['id']}:{s['name']}" for s in old[:6])
            self.send(f"Old snapshots ({len(old)})", f"Older than {self.snapshot_days} days: {names}. They hold disk space and slow back-ups.", "info")

    def evaluate_net(self, net, new_devices=()):
        """Docker containers that restart or are unhealthy, devices that were not on the network before, and probing."""
        import ipaddress
        if not net or not net.get("ts"):
            return
        for c in net.get("docker") or []:
            key = f"docker:{c['ct']}:{c['name']}"
            prev = self.state.get(key + ":restarts")
            self.state[key + ":restarts"] = c["restarts"]
            why = ("is restarting" if c["state"] in ("restarting", "dead") else "is unhealthy" if c["health"] == "unhealthy" and c["state"] == "running"
                   else f"restarted {c['restarts'] - prev} time(s) since the last check" if prev is not None and c["restarts"] > prev else "")
            if why and self._cool(key, 6 * 3600):
                self.send(f"Docker container {c['name']} {why.split(' since')[0]}", f"Guest {self.guest_names.get(int(c['ct']), c['ct']) if str(c['ct']).isdigit() else c['ct']}, "
                          f"image {c['image']}, status: {c['status']}.", "warn", keys=(f"guest:{c['ct']}",) if str(c["ct"]).isdigit() else ())
        fresh = [d for d in new_devices if not self.state.get("lan:" + d["mac"])]
        for d in fresh:
            self.state["lan:" + d["mac"]] = True
        if fresh:
            self.send("New device on your network", "; ".join(f"{d['ip']} ({d['mac']})" for d in fresh[:6])
                      + ". Accept it in the Server tab when it is yours.", "warn")
        self.evaluate_logs(net.get("logs"))
        for s in (net.get("attacks") or {}).get("scanners") or []:
            try:
                public = not ipaddress.ip_address(s["ip"]).is_private
            except ValueError:
                public = False
            if public and s["sus"] >= 10 and self._cool("probe:" + s["ip"], 86400):
                self.send(f"Probing from {s['ip']}", f"{s['sus']} suspicious requests in the last hour, for example {', '.join(s['paths'][:2]) or 'various paths'}. "
                          "Nothing is blocked by Labdash; the sites are only reachable through your proxy rules.", "warn")

    def _being_updated(self, keys):
        """True for alerts about the container that labdash-safe-update.sh is stopping right now."""
        try:
            ct = self.safe_active()
        except Exception:
            return False
        return bool(ct) and f"guest:{ct}" in keys

    def evaluate_safe_updates(self, results):
        """Report each result of the safe-update script once. The first call only sets the baseline."""
        if results is None:
            return
        newest = max((r["ts"] for r in results), default=0)
        last = self.state.get("safeupd")
        self.state["safeupd"] = max(newest, last or 0)
        if last is None:
            return
        for r in results:
            if r["ts"] <= last:
                continue
            name = r["name"] or r["ct"]
            keys = (f"guest:{r['ct']}",)
            if r["status"] == "ok":
                self.send(f"Updated {name}: {r['packages']} packages", "Health check passed." + (f" ({r['reason']})" if r["reason"] else ""), "info", keys=keys)
            elif r["status"] == "rolled_back":
                self.send(f"Update of {name} rolled back", f"{r['packages']} packages did not work out: {r['reason']}. The old disk is back and the container runs again.", "bad", ping=True, keys=keys)
            elif r["status"] == "rollback_failed":
                self.send(f"Update of {name} failed and the rollback failed too", r["reason"], "bad", ping=True, critical=True, keys=keys)
            else:
                self.send(f"Update of {name} skipped", r["reason"], "warn", keys=keys)

    def evaluate_logs(self, logs):
        """A guest (or the host) that suddenly writes many more error lines than its own norm, and many failed SSH logins.
        The norm is a slow average of earlier checks; the first check only sets it."""
        if not logs:
            return
        items = [(k, v) for k, v in (logs.get("ct") or {}).items()] + ([("pve", logs["host"])] if logs.get("host") else [])
        seen = {k for k, _ in items}
        for k, v in items:
            key = "logs:" + k
            base = self.state.get(key, 0 if self.state.get("logs_ready") else None)
            n = v["errors"]
            if base is not None and n >= max(self.log_errors, base * 5) and self._cool(key, 86400):
                name = self.guest_names.get(int(k), k) if k.isdigit() else k
                self.send(f"Many errors in the log of {name}", f"{n} error lines in the last hour (usual: about {base:.0f}), mostly from "
                          f"{', '.join(v['top']) or 'unknown'}.", "warn", keys=(f"guest:{k}",) if k.isdigit() else ())
            self.state[key] = n if base is None else base * 0.8 + n * 0.2
        for k in [k for k in self.state if k.startswith("logs:") and k[5:] not in seen]:
            self.state[k] *= 0.8                                # a guest without errors drifts to a norm of zero
        self.state["logs_ready"] = True
        failed = logs.get("ssh_failed") or 0
        if failed >= self.ssh_failed and self._cool("sshfail", 86400):
            self.send("Many failed SSH logins on the host", f"{failed} failed attempts in the last hour. Is port 22 reachable from the internet?", "warn")

    def evaluate_latency(self, lat):
        """An app or site that stays much slower than its own week (three checks in a row, once a day at most)."""
        for iid, v in (lat or {}).items():
            slow = v["n"] >= 100 and v["avg1"] is not None and v["avg7"] is not None and v["avg1"] > max(v["avg7"] * 2.5, v["avg7"] + 400)
            key = "slow:" + iid
            self.counts[key] = self.counts.get(key, 0) + 1 if slow else 0
            if self.counts[key] >= 3 and self._cool(key, 86400):
                name = iid.split("|")[-1].replace("site:", "")
                self.send(f"Slower than usual: {name}", f"{v['avg1']} ms in the last hour, {v['avg7']} ms on average over the week.", "warn",
                          keys=(("site:" + name) if iid.startswith("site:") else "app:" + iid,))

    def evaluate_temp_trend(self, trend):
        """A temperature that stays well above its own week (not just above a fixed limit)."""
        for name, t in (trend or {}).items():
            key = "temprise:" + name
            self.counts[key] = self.counts.get(key, 0) + 1 if t["rising"] else 0
            if self.counts[key] >= 3 and self._cool(key, 86400):
                self.send(f"{name} runs hotter than usual", f"{t['now']:.0f} C now, {t['avg7']:.0f} C on average over the last week "
                          f"(day maximum {t['max24']:.0f} C). Check the fans and dust.", "warn")

    def evaluate_copies(self, copies):
        """Weekly reminder when a plain file copy has fallen behind its source."""
        for c in copies or []:
            missing = c["files"] - c["copied"]
            if missing > 0 and self._cool("copy:" + c["name"], 7 * 86400):
                self.send(f"Copy of {c['name']} is behind", f"{missing} of {c['files']} files are not in the copy.",
                          "warn")

    def evaluate_restore(self, now=None):
        if not self.restore_days:
            return
        age = self.settings.restore_age(now)
        if age >= self.restore_days and self._cool("restore", 7 * 86400):
            self.send("Time to test a restore", f"No restore test recorded for {age} days.", "info")

    def _buttons(self, guest_id, action):
        if not guest_id or not self.controllable(guest_id):
            return None
        label = "Start" if action == "start" else "Restart"
        return [(f"{label} {guest_id}", f"{action}:{guest_id}")]

    @staticmethod
    def _app_keys(a):
        return ("app:" + a["id"],) + ((f"guest:{a['guest']}",) if a.get("guest") else ())

    def evaluate_apps(self, apps, summary=None):
        """Outage and recovery messages for app tiles. A stopped guest is already reported, so its apps stay quiet."""
        stopped = {g["id"] for g in (summary or {}).get("guests", []) if not g["running"]}
        for a in apps or []:
            if a.get("guest") in stopped:
                continue
            key = "app:" + a["id"]
            fails = 0 if a["ok"] else self.counts.get(key, 0) + 1
            self.counts[key] = fails
            down = self.state.get(key + ":down", False)
            if not self.apps_ready:
                self.state[key + ":down"] = not a["ok"]   # silent baseline
            elif fails >= 2 and not down:
                self.state[key + ":down"] = True
                self.send(f"App down: {a['name']}", "Two consecutive checks failed.", "bad", ping=True,
                          keys=self._app_keys(a), buttons=self._buttons(a.get("guest"), "reboot"))
            if self.apps_ready and not a["ok"]:
                self._autoheal(a, fails)
            elif a["ok"] and down:
                self.state[key + ":down"] = False
                self.send(f"App recovered: {a['name']}", "", "ok", keys=self._app_keys(a))
        if apps:
            self.apps_ready = True

    def _cool(self, key, seconds=None):
        """Return True if a notification for ``key`` may be sent now, and start its cooldown."""
        now = time.time()
        if now - self.sent.get(key, 0) < (seconds or self.cooldown):
            return False
        self.sent[key] = now
        return True

    def evaluate(self, summary, error, services, backups, certs):
        """Compare the latest snapshot with the previous state and send notifications for changes."""
        prev = self.state.get("proxmox_error")
        if self.ready and error and not prev:
            self.send("Proxmox unreachable", error, "bad", ping=True, critical=True)
        if self.ready and prev and not error:
            self.send("Proxmox reachable again", "", "ok")
        self.state["proxmox_error"] = bool(error)
        if summary:
            self._nodes(summary)
            self._guests(summary)
            self.ready = True
        self._services(services)
        if summary and time.time() - self.started > 120 and self._cool("daily", 86400):
            self._daily(summary, backups, certs)

    def evaluate_sites(self, sites):
        """Notify when a monitored website has a failing check twice in a row, and when it recovers.
        Warnings (for example a certificate that expires soon) are sent at most once per cooldown."""
        for s in sites:
            key = "site:" + s["name"]
            bad = [f"{c['name']}: {c['detail']}" for c in s["checks"] if c["level"] == "bad"]
            warn = [f"{c['name']}: {c['detail']}" for c in s["checks"] if c["level"] == "warn"]
            fails = self.counts.get(key, 0)
            fails = fails + 1 if bad else 0
            self.counts[key] = fails
            down = self.state.get(key + ":down", False)
            if fails >= 2 and not down:
                self.state[key + ":down"] = True
                if self.sites_ready:
                    self.send(f"Website problem: {s['name']}", "\n".join(bad), "bad", ping=True,
                                keys=(key,))
            elif not bad and down:
                self.state[key + ":down"] = False
                if self.sites_ready:
                    self.send(f"Website OK again: {s['name']}", "", "ok", keys=(key,))
            if warn and not bad and self.sites_ready and self._cool(key + ":warn"):
                self.send(f"Website warning: {s['name']}", "\n".join(warn), "warn", keys=(key,))
        if sites:
            self.sites_ready = True

    def evaluate_heartbeats(self, beats):
        """A scheduled job that stays silent for longer than its interval plus grace, or reports a failure."""
        for b in beats:
            key = "beat:" + b["name"]
            bad = b["state"] in ("late", "failed")
            down = self.state.get(key, False)
            if bad and not down:
                self.state[key] = True
                if self.beats_ready:
                    what = "reported a failure" if b["state"] == "failed" else "has not reported in time"
                    self.send(f"Job problem: {b['name']}", f"The job {what}." + (f" {b['note']}" if b.get("note") else ""),
                                "bad", ping=True, keys=(key,))
            elif not bad and down:
                self.state[key] = False
                if self.beats_ready:
                    self.send(f"Job OK again: {b['name']}", "", "ok", keys=(key,))
        if beats:
            self.beats_ready = True

    def evaluate_updates(self, results):
        """Tell once per new release when an app runs an older version (the first poll after a start stays quiet)."""
        for u in results:
            key = "upd:" + u["name"]
            if u["behind"] and self.state.get(key) != u["latest"]:
                self.state[key] = u["latest"]
                if self.updates_ready:
                    self.send(f"Update available: {u['name']}", f"Running {u['current']}, latest release {u['latest']}.",
                              "info", keys=(key,))
            elif not u["behind"] and u["ok"]:
                self.state.pop(key, None)
        if results:
            self.updates_ready = True

    def evaluate_security(self, findings, min_rank=3):
        """A vulnerability that is new for an installed version: important ones (and every actively exploited one) are sent.

        The first run after a start only records what is known. A CVE that disappears (the app was updated) is forgotten.
        """
        from labdash.security import RANK
        current = set()
        for f in findings:
            key = f"cve:{f['app']}|{f['id']}"
            current.add(key)
            if key in self.state:
                continue
            self.state[key] = True
            if not self.security_ready:
                continue
            if not (f["kev"] or RANK.get(f["severity"], 0) >= min_rank):
                continue
            score = f" CVSS {f['score']}" if f.get("score") else ""
            epss = f", exploit chance {f['epss']}%" if f.get("epss") is not None else ""
            tag = "ACTIVELY EXPLOITED. " if f["kev"] else ""
            self.send(f"{'Exploited vulnerability' if f['kev'] else 'New vulnerability'}: {f['app']} {f['id']}",
                      f"{tag}{f['app']} {f['version']} ({f['severity']}{score}{epss}). {f['summary'][:200]}",
                      "bad" if f["kev"] or f["severity"] == "critical" else "warn", ping=f["kev"], critical=f["kev"], keys=(key,))
        for key in [k for k in self.state if k.startswith("cve:") and k not in current]:
            del self.state[key]
        self.security_ready = True

    def evaluate_certs(self, names):
        """Certificates that appeared in Certificate Transparency for your domains and were not there before."""
        if names:
            self.send("New certificate for your domain", ", ".join(names[:8]) + (f" (+{len(names) - 8} more)" if len(names) > 8 else "")
                      + ". A new site of yours, or a certificate you did not ask for?", "warn", keys=("certwatch",))

    def evaluate_security_updates(self, counts, ts):
        """Containers with pending Debian security updates (from the daily host facts run)."""
        if not ts or not isinstance(counts, dict):
            return
        for gid, n in counts.items():
            key = f"secupd:{gid}"
            was = self.state.get(key, 0)
            self.state[key] = n
            if n and not was and self.security_ready:
                name = self.guest_names.get(int(gid), gid) if str(gid).isdigit() else gid
                self.send(f"Security updates waiting: {name}", f"{n} pending update(s) come from the Debian security archive.",
                          "warn", keys=(key,))

    def evaluate_dns(self, results):
        """A DNS name that fails twice in a row, and its recovery."""
        for d in results:
            key = "dns:" + d["name"]
            self.counts[key] = 0 if d["ok"] else self.counts.get(key, 0) + 1
            down = self.state.get(key, False)
            if self.counts[key] >= 2 and not down:
                self.state[key] = True
                if self.dns_ready:
                    self.send(f"DNS problem: {d['name']}", f"{d['host']}: {d['error'] or 'no answer'}", "bad", ping=True, keys=(key,))
            elif d["ok"] and down:
                self.state[key] = False
                if self.dns_ready:
                    self.send(f"DNS OK again: {d['name']}", "", "ok", keys=(key,))
        if results:
            self.dns_ready = True

    def evaluate_quorum(self, quorum):
        """The cluster lost quorum (for example both nodes and the QDevice cannot see each other)."""
        if not quorum:
            return
        down = self.state.get("quorum", False)
        if not quorum["quorate"] and not down:
            self.state["quorum"] = True
            self.send("Cluster has no quorum", f"{quorum['online']} of {quorum['nodes']} nodes online.", "bad", ping=True, keys=("quorum",))
        elif quorum["quorate"] and down:
            self.state["quorum"] = False
            self.send("Cluster quorum restored", "", "ok", keys=("quorum",))

    def evaluate_reminders(self, due):
        """Tell once when a reminder becomes due."""
        for r in due:
            key = "rem:" + r["id"]
            if not self.state.get(key):
                self.state[key] = True
                self.send(f"Reminder: {r['text']}", f"Due {r['date']}.", "info", keys=(key,))

    def evaluate_memory(self, summary):
        """Swap that stays nearly full means the host is short of memory: name the biggest guests."""
        for n in summary["nodes"]:
            total, used = n.get("swap_total") or 0, n.get("swap_used") or 0
            if not n["online"] or not total:
                continue
            pct = 100 * used / total
            key = "swap:" + n["name"]
            self.counts[key] = self.counts.get(key, 0) + 1 if pct >= self.swap_percent else 0
            if self.counts[key] >= 3 and self._cool(key):
                top = sorted((g for g in summary["guests"] if g["node"] == n["name"] and g["running"]),
                             key=lambda g: g["mem_used"], reverse=True)[:3]
                self.send(f"Swap almost full: {n['name']}", f"{pct:.0f}% of the swap is in use (threshold {self.swap_percent}%). "
                          "Biggest guests: " + ", ".join(f"{g['name']} {g['mem_used'] / 1e9:.1f} GB" for g in top),
                          "warn", [("Node", n["name"]), ("Swap", f"{pct:.0f}%")], keys=(key,))

    def evaluate_hosts(self, hosts):
        """Send notifications for agent hosts (Windows, macOS, Linux): offline, back online, RAM and storage."""
        for h in hosts:
            key = "host:" + h["id"]
            fails = self.counts.get(key, 0)
            fails = 0 if h["online"] else fails + 1
            self.counts[key] = fails
            down = self.state.get(key + ":down", False)
            if fails >= 2 and not down:
                self.state[key + ":down"] = True
                if self.hosts_ready:
                    self.send(f"Host offline: {h['name']}", h.get("error") or "No response from the agent.",
                                "bad", ping=True)
            elif h["online"] and down:
                self.state[key + ":down"] = False
                if self.hosts_ready:
                    self.send(f"Host back online: {h['name']}", "", "ok")
            if not h["online"]:
                continue
            limits = (("RAM", mem_percent(h), h.get("ram_limit") or self.ram),
                      ("Storage", disk_percent(h), h.get("disk_limit") or self.disk))
            for label, pct, thr in limits:
                ck = f"{label}:{key}"
                self.counts[ck] = self.counts.get(ck, 0) + 1 if pct >= thr else 0
                if self.counts[ck] >= 3 and self._cool(ck):
                    self.send(f"{label} almost full: {h['name']}", f"{pct:.0f}% in use (threshold {thr}%).",
                                "warn", [("Host", h["name"]), (label, f"{pct:.0f}%")])
        if hosts:
            self.hosts_ready = True

    def _nodes(self, summary):
        for n in summary["nodes"]:
            key = "node:" + n["name"]
            was = self.state.get(key)
            if self.ready and was is True and not n["online"]:
                self.send(f"Node offline: {n['name']}", "The node is no longer responding.", "bad", ping=True,
                            critical=True)
            if self.ready and was is False and n["online"]:
                self.send(f"Node back online: {n['name']}", "", "ok")
            self.state[key] = n["online"]
            if not n["online"]:
                continue
            for label, pct, thr in (("RAM", mem_percent(n), self.ram), ("Storage", disk_percent(n), self.disk)):
                ck = f"{label}:{n['name']}"
                self.counts[ck] = self.counts.get(ck, 0) + 1 if pct >= thr else 0
                if self.counts[ck] >= 3 and self._cool(ck):
                    self.send(f"{label} almost full: {n['name']}", f"{pct:.0f}% in use (threshold {thr}%).",
                                "warn", [("Node", n["name"]), (label, f"{pct:.0f}%")])

    def _guests(self, summary):
        for g in summary["guests"]:
            key = f"guest:{g['id']}"
            was = self.state.get(key)
            name = f"{g['name']} ({g['type']} {g['id']})"
            if self.ready and g["id"] not in self.ignore:
                if was is True and not g["running"]:
                    more = self.deps.get(g["id"])
                    note = (" Alerts for " + ("all apps" if "*" in more else ", ".join(sorted(more))) + " are held back while it is down.") if more else ""
                    self.send(f"Stopped: {name}", f"On node {g['node']}.{note}", "bad", ping=True, keys=(key,),
                              buttons=self._buttons(g["id"], "start"))
                elif was is False and g["running"]:
                    self.send(f"Started: {name}", f"On node {g['node']}.", "ok", keys=(key,))
            self.state[key] = g["running"]
            self.guest_names[g["id"]] = g["name"]

    def _services(self, services):
        for s in services or []:
            key = "svc:" + s["name"]
            fails = self.counts.get(key, 0)
            fails = 0 if s["ok"] else fails + 1
            self.counts[key] = fails
            down = self.state.get(key + ":down", False)
            if fails >= 2 and not down:
                self.state[key + ":down"] = True
                if self.ready:
                    self.send(f"Service down: {s['name']}", "Two consecutive checks failed.", "bad", ping=True,
                              keys=(key,))
            elif s["ok"] and down:
                self.state[key + ":down"] = False
                if self.ready:
                    self.send(f"Service recovered: {s['name']}", "", "ok", keys=(key,))

    def _daily(self, summary, backups, certs):
        if backups is not None:
            limit = time.time() - self.backup_hours * 3600
            old = []
            for g in summary["guests"]:
                if g["id"] in self.backup_ignore:
                    continue
                b = backups.get(g["id"])
                if not b or b["last"] < limit:
                    old.append(f"{g['name']} ({g['id']})" + ("" if b else " - never backed up"))
            if old:
                self.send("Outdated backups", "\n".join(old)[:3000], "warn")
        soon = [f"{c['name']}: {c['days']} days left" for c in certs or []
                if c.get("days") is not None and c["days"] < self.cert_days]
        if soon:
            self.send("Certificate expiring soon", "\n".join(soon), "warn", ping=True)
