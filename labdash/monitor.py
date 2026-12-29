"""Background task that polls Proxmox, records history and drives alerting."""
import copy
import threading
import time

from labdash import backups as backup_info
from labdash.monitoring import NetRates, load_facts, temp_trend, node_memory, physical_disks, quorum, storages
from labdash.proxmox import ProxmoxError, failed_backups, list_backups, summarize


class Monitor:
    def __init__(self, client, discovery, checker, certs, history, alerts, poll_seconds=30, hosts=None, apps=None,
                 facts_file=None, heartbeats=None):
        self.client, self.discovery, self.checker = client, discovery, checker
        self.heartbeats = heartbeats
        self.reminders = None
        self.quorum = None
        self.certs, self.history, self.alerts = certs, history, alerts
        self.poll_seconds = poll_seconds
        self.hosts = hosts
        self.apps = apps
        self.summary = None
        self.error = None
        self.updated = None
        self.backups = None
        self._backup_ts = 0
        self.forecasts = {}
        self.temp_trend = {}
        self.net_hook = None
        self.facts_file = facts_file
        self.facts = load_facts(None)
        self.net = NetRates()
        self.storages = []
        self.inventory = {"items": [], "errors": []}
        self.runs = []
        self.jobs = None
        self.hooks = []
        self.disks = None
        self._disk_ts = 0
        self._lock = threading.Lock()

    def start(self):
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            try:
                self.poll()
            except Exception as e:  # the loop must never stop
                with self._lock:
                    self.error = f"Internal error: {e.__class__.__name__}: {e}"
            time.sleep(self.poll_seconds)

    def poll(self):
        """Fetch the current state once and update history and alerts."""
        summary, error, resources = None, None, None
        try:
            if not getattr(self.client, "disabled", False):
                resources = self.client.resources()
                summary = summarize(resources)
        except ProxmoxError as e:
            error = str(e)
        failures = None
        if summary:
            self.discovery.update_resources(summary)
            self.net.apply(summary, resources)
            self.quorum = quorum(self.client)
            for n in summary["nodes"]:
                n.update({"swap_used": 0, "swap_total": 0})
            for name, mem in node_memory(self.client, [n["name"] for n in summary["nodes"] if n["online"]]).items():
                next(n for n in summary["nodes"] if n["name"] == name).update(mem)
            self.storages = storages(resources)
            if time.time() - self._disk_ts > 3600:
                self.disks = physical_disks(self.client, [n["name"] for n in summary["nodes"] if n["online"]])
                self._disk_ts = time.time()
            self.history.record(summary)
            self.history.record_disk(summary)
            self.history.record_storages(self.storages)
            for s in self.storages:
                s["forecast_days"] = self.history.disk_forecast("st:" + s["name"])
            self.forecasts = {n["name"]: self.history.disk_forecast(n["name"]) for n in summary["nodes"]}
            if time.time() - self._backup_ts > 600:
                self.backups = list_backups(self.client, resources)
                self.inventory = backup_info.inventory(self.client, resources)
                self.jobs = backup_info.jobs(self.client)
                self.runs = backup_info.runs(self.client, [n["name"] for n in summary["nodes"] if n["online"]])
                self._backup_ts = time.time()
                failures = failed_backups(self.client, [n["name"] for n in summary["nodes"] if n["online"]])
        with self._lock:
            self.summary, self.error, self.updated = summary, error, time.time()
        apps = self.apps.status() if self.apps else []
        self.history.record_apps(apps)
        self.facts = load_facts(self.facts_file)
        self.alerts.begin()
        self.alerts.evaluate(summary, error, self.checker.get(), self.backups, self.certs.get())
        self.alerts.evaluate_apps(apps, summary)
        if self.reminders:
            self.alerts.evaluate_reminders(self.reminders.due())
        if summary:
            self.alerts.evaluate_memory(summary)
            self.alerts.evaluate_quorum(self.quorum)
        if self.heartbeats and self.heartbeats.entries:
            self.alerts.evaluate_heartbeats(self.heartbeats.status())
        self.alerts.evaluate_tasks(failures)
        if summary:
            self.alerts.evaluate_coverage(self.jobs, summary["guests"])
        self.alerts.evaluate_forecast(self.forecasts)
        self.alerts.evaluate_hardware(self.disks, self.facts["temps"])
        self.history.record_temps(self.facts["temps"])
        self.temp_trend = temp_trend(self.history, self.facts["temps"], self.alerts.temp_rise)
        self.alerts.evaluate_temp_trend(self.temp_trend)
        self.alerts.evaluate_latency(self.history.latency())
        if self.net_hook:
            self.net_hook(self.facts.get("net"))
        self.alerts.evaluate_health(self.facts.get("health"))
        self.alerts.evaluate_soc(self.facts.get("soc"))
        self.alerts.evaluate_ops(self.facts.get("ops"))
        self.alerts.evaluate_crons(self.facts.get("ops"))
        self.alerts.evaluate_safe_updates(self.facts.get("safe_updates"))
        self.alerts.evaluate_copies(self.facts["copies"])
        self.alerts.evaluate_restore()
        self.alerts.evaluate_security_updates(self.facts.get("security"), self.facts.get("updates_ts"))
        if self.hosts:
            hosts = self.hosts.get()
            self.history.record_hosts(hosts)
            self.history.record_apps([{"id": "host:" + h["id"], "ok": h["online"], "ms": h.get("ms")} for h in hosts])
            self.alerts.evaluate_hosts(hosts)
        self.alerts.flush()
        self.alerts.tick(summary, self.backups, apps)
        for hook in self.hooks:
            hook()

    def get(self):
        """Return a deep copy of the latest snapshot."""
        with self._lock:
            return {"summary": copy.deepcopy(self.summary), "error": self.error,
                    "updated": self.updated, "backups": copy.deepcopy(self.backups)}
