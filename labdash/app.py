"""Flask application factory and command-line entry point for Labdash."""
import hashlib
import argparse
import json
import os
import re
import threading
import time
from types import SimpleNamespace

from flask import Flask, Response, jsonify, render_template, request

from labdash import __version__, auth
from labdash import uiconfig
from labdash import wol
from labdash import backups as backup_info
from labdash.alerts import Alerts
from labdash.alertsettings import AlertSettings
from labdash.apps import Apps
from labdash.certs import CertChecker
from labdash.config import DEFAULT_PATH, load_config
from labdash.discovery import Discovery
from labdash import atlas as atlas_map
from labdash import auth as auth_mod, capacity, cfgedit, network, prom, security, webwatch, snooze, timeline, window as maint_window
from labdash.exporter import to_markdown
from labdash.dnscheck import DnsChecker
from labdash.heartbeat import Heartbeats
from labdash.outside import Outside
from labdash.history import History
from labdash.hosthelper import HelperError, HostHelper
from labdash.hosts import HostPoller
from labdash.icons import Icons
from labdash.integrations import Widgets
from labdash.links import safe_url
from labdash.media import Media
from labdash.monitor import Monitor
from labdash.monitoring import SpeedTest
from labdash.notifier import Discord, Telegram, MultiNotifier
from labdash.reminders import Reminders
from labdash import insights, pwa, routes_ops
from labdash import usage as usage_mod
from labdash.proxmox import NoProxmox, ProxmoxClient, ProxmoxError
from labdash.push import Push
from labdash.schedules import Schedules
from labdash.services import ServiceChecker
from labdash.sitecheck import SiteChecker
from labdash.updates import UpdateChecker
from labdash.versioncheck import VersionCheck

VALID_ACTIONS = ("start", "shutdown", "reboot")


def create_app(cfg, history_path="history.db"):
    """Build the Flask app and its background workers from a configuration dictionary."""
    base_cfg = cfg
    ui_file = cfg.get("ui_config_file", "ui_config.yaml")
    cfg = uiconfig.apply(cfg, ui_file)
    px = cfg.get("proxmox") or {}
    proxmox_on = bool(px.get("host") and px.get("token_id") and px.get("token_secret"))
    client_args = dict(host=px.get("host"), port=px.get("port", 8006), verify_ssl=px.get("verify_ssl", False),
                       scheme=px.get("scheme", "https"), pin_sha256=px.get("pin_sha256"))
    client = ProxmoxClient(token_id=px["token_id"], token_secret=px["token_secret"],
                           timeout=px.get("timeout", 5), **client_args) if proxmox_on else NoProxmox()

    # Optional, separate write token for power actions. Disabled by default.
    act = cfg.get("actions") or {}
    actions_on = bool(proxmox_on and act.get("enabled") and act.get("token_id") and act.get("token_secret") and auth.enabled(cfg))
    action_client = ProxmoxClient(token_id=act["token_id"], token_secret=act["token_secret"], timeout=15,
                                  **client_args) if actions_on else None
    allowed_actions = [a for a in (act.get("allowed") or list(VALID_ACTIONS)) if a in VALID_ACTIONS]
    protected = {int(x) for x in (act.get("protected_guests") or [])}
    action_log = []

    discovery = Discovery(client, cfg)
    checker = ServiceChecker(cfg.get("services"))

    apps = Apps(cfg)
    widgets = Widgets(cfg.get("widgets"), interval=cfg.get("widget_seconds", 60))
    certs = CertChecker(cfg.get("cert_checks"))
    sites = SiteChecker(cfg.get("site_checks"), interval=cfg.get("site_check_seconds", 600),
                        extra_path=cfg.get("sites_extra_file", "sites_extra.json"))
    reminders = Reminders(cfg.get("reminders_file", "reminders.json"))
    update_checker = UpdateChecker(cfg.get("update_checks"), interval=cfg.get("update_check_hours", 6) * 3600)
    sec_cfg = cfg.get("security") or {}
    sec_feed = security.SecurityFeed(sec_cfg, lambda: {u["name"]: u["current"] for u in update_checker.get() if u.get("current")},
                                     state_path=os.path.join(os.path.dirname(os.path.abspath(cfg.get("alert_settings_file", "alert_settings.json"))),
                                                             "security_state.json"))
    lan_cfg = cfg.get("lan") or {}
    lan = network.LanWatch(os.path.join(os.path.dirname(os.path.abspath(cfg.get("alert_settings_file", "alert_settings.json"))), "lan_known.json"),
                           lan_cfg.get("names"), lan_cfg.get("ignore") or [])
    web_watch = webwatch.WebWatch(cfg.get("domain_watch"), os.path.join(os.path.dirname(os.path.abspath(cfg.get("alert_settings_file", "alert_settings.json"))),
                                                                       "webwatch_state.json"))
    dns_checker = DnsChecker(cfg.get("dns_checks"), interval=cfg.get("dns_check_seconds", 300))
    heartbeats = Heartbeats(cfg.get("heartbeats"), cfg.get("heartbeat_file", "heartbeats.json"),
                            os.environ.get(cfg.get("heartbeat_token_env") or "LABDASH_HEARTBEAT_TOKEN", ""))
    history = History(path=history_path, retention_days=(cfg.get("history") or {}).get("retention_days", 7))
    timeline.record_version(history, os.path.join(os.path.dirname(os.path.abspath(cfg.get("alert_settings_file", "alert_settings.json"))),
                                                  "last_version.txt"), __version__)
    discord = Discord(cfg.get("discord"))
    telegram = Telegram(cfg.get("telegram"))
    push = Push(cfg.get("push"))
    notifier = MultiNotifier(discord, telegram, push)
    settings = AlertSettings(cfg.get("alert_settings_file", "alert_settings.json"), cfg.get("alerts"))
    alerts = Alerts(notifier, cfg, history, settings)

    def sites_updated(results):
        alerts.evaluate_sites(results)
        history.record_apps([{"id": "site:" + s["name"], "ok": s["ok"], "ms": None} for s in results])
    sites.on_update = sites_updated
    hosts = HostPoller(cfg.get("hosts"), interval=cfg.get("poll_seconds", 30))
    def safe_active():
        """Container id from the file labdash-safe-update.sh leaves while it works (ignored when older than 40 minutes)."""
        try:
            path = os.path.join(os.path.dirname(os.path.abspath(cfg.get("alert_settings_file", "alert_settings.json"))), "safe-update-active.json")
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            return str(d["ct"]) if time.time() < float(d["until"]) else None
        except (OSError, ValueError, KeyError, TypeError):
            return None
    alerts.safe_active = safe_active
    alerts.heal = lambda gid: run_power(gid, "reboot", "auto-heal")[0]
    alerts.weekly_extra = lambda: {"uptime": history.uptime(), "updates": update_checker.get(),
                                   "beats": heartbeats.status() if heartbeats.entries else []}
    update_checker.on_update = alerts.evaluate_updates
    sec_feed.on_update = lambda findings, apps: alerts.evaluate_security(findings, sec_feed.min_rank)
    sec_feed.on_certs = alerts.evaluate_certs
    web_watch.on_events = lambda events: [alerts.send(t, text, lvl) for t, text, lvl in events]
    alerts.security_summary = lambda: sec_feed.summary() if sec_feed.enabled and sec_feed.checked else None
    dns_checker.on_update = alerts.evaluate_dns
    monitor = Monitor(client, discovery, checker, certs, history, alerts, poll_seconds=cfg.get("poll_seconds", 30),
                      hosts=hosts, apps=apps, facts_file=cfg.get("facts_file"), heartbeats=heartbeats)
    monitor.reminders = reminders
    speed = SpeedTest(cfg.get("speedtest"), history)

    bookmarks = [{"label": b.get("label") or b.get("url"), "url": safe_url(b.get("url"))}
                 for b in (cfg.get("links") or []) if isinstance(b, dict) and safe_url(b.get("url"))]
    node_extra = cfg.get("nodes") or {}

    app = Flask(__name__)
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 86400    # the page URL carries ?v=<version>, so a new release refetches
    auth.setup(app, cfg)

    def build_status():
        snap = monitor.get()
        data = snap["summary"] or {"nodes": [], "guests": []}
        data["error"] = snap["error"]
        data["loading"] = snap["updated"] is None
        data["proxmox_enabled"] = proxmox_on
        if snap["summary"]:
            discovery.apply(data)
            if data["nodes"] and not data["guests"]:
                data["error"] = ("Connected, but no VMs or containers are visible: grant the PVEAuditor role "
                                 "on path / to both the user and the token.")
        for n in data["nodes"]:
            extra = node_extra.get(n["name"]) or {}
            n["tailscale"] = extra.get("tailscale")
            n["note"] = extra.get("note")
        backups = snap["backups"]
        for g in data["guests"]:
            b = backups.get(g["id"]) if backups is not None else None
            g["backup"] = {"last": b["last"], "size": b["size"]} if b else None
        data["backups_available"] = backups is not None
        data["hosts"] = hosts.get()
        data["services"] = checker.get()
        data["apps"] = apps.get()
        data["widgets"] = widgets.get()
        data["certs"] = certs.get()
        data["sites"] = sites.get()
        data["heartbeats"] = heartbeats.status()
        data["app_updates"] = update_checker.get()
        data["reminders"] = reminders.list()
        data["dns"] = dns_checker.get()
        data["quorum"] = monitor.quorum
        data["links"] = bookmarks
        data["auth"] = auth.enabled(cfg)
        data["actions"] = allowed_actions if actions_on else []
        data["alerts_on"] = notifier.enabled
        data["alerts_via"] = [type(n).__name__ for n in notifier.notifiers]
        data["protected"] = sorted(protected)
        for g in data["guests"]:
            g["expected_stopped"] = g["id"] in alerts.expected_stopped and not g["running"]
        data["alert_settings"] = settings.public()
        data["atlas"] = atlas_map.build(data, apps.npm_hosts())
        data["forecasts"] = monitor.forecasts
        data["uptime"] = history.uptime()
        data["storages"] = monitor.storages
        data["disks"] = monitor.disks or []
        data["temps"] = monitor.facts["temps"]
        data["updates"] = monitor.facts["updates"]
        data["updates_ts"] = monitor.facts["updates_ts"]
        data["security_updates"] = monitor.facts.get("security", {})
        data["latency"] = history.latency()
        net = monitor.facts.get("net") or {}
        data["net"] = {"docker": net.get("docker", []), "attacks": net.get("attacks"), "ts": net.get("ts"), "lan": lan.view(net.get("lan"))}
        data["hw"] = {**monitor.facts.get("health", {}), "trend": monitor.temp_trend, "safe_updates": monitor.facts.get("safe_updates", []), "cpu": monitor.facts.get("cpu", {}),
                      "temp_graphs": history.temp_graphs(monitor.temp_trend)}
        soc = monitor.facts.get("soc")
        data["soc"] = soc if soc and time.time() - (soc.get("ts") or 0) <= 1800 else None
        ops = monitor.facts.get("ops")
        data["ops"] = ops if ops and time.time() - (ops.get("ts") or 0) <= 7200 else None
        data["since"] = insights.since(history.events(200), history.actions(100))
        data["usage"] = usage.summary({str(g["id"]): g["name"] for g in data["guests"]})
        data["ram_advice"] = insights.ram_advice(history.guest_memory(), data["guests"])
        data["vulns"] = sec_feed.summary() if sec_feed.enabled and sec_feed.checked else None
        data["failed_units"] = monitor.facts["failed"]
        data["failed_ts"] = monitor.facts["failed_ts"]
        data["speed"] = speed.get()
        data["backup_hours"] = alerts.backup_hours
        data["now"] = int(time.time())
        data["version"] = __version__
        data["widget_prefs"] = apps.widget_prefs()
        data["app_icons"] = bool(cfg.get("app_icons", True))
        data["push"] = push.public_key if push.enabled else None
        data["updated"] = time.strftime("%H:%M:%S", time.localtime(snap["updated"])) if snap["updated"] else "-"
        return data

    @app.route("/")
    def index():
        return render_template("index.html", refresh=cfg.get("refresh_seconds", 15), version=__version__)

    @app.route("/status")
    def status_page():
        """One board with every site, app and device; reads /api/status, so it needs the same login as the dashboard."""
        return render_template("status.html")

    @app.route("/healthz")
    def healthz():
        return "ok"

    status_cache = {"at": 0.0, "data": None}
    status_lock = threading.Lock()
    status_ttl = float(cfg.get("status_cache_seconds", 2))

    def cached_status():
        """Several open tabs and the wall display ask at the same time: build the payload once per ``status_cache_seconds``
        (one build at a time, the others wait for it and reuse it)."""
        if status_ttl <= 0:
            return build_status()
        with status_lock:
            if status_cache["data"] is None or time.time() - status_cache["at"] >= status_ttl:
                status_cache["data"], status_cache["at"] = build_status(), time.time()
            return status_cache["data"]

    @app.route("/api/status")
    def status():
        data = cached_status()
        # Unchanged data answers 304 with no body. ``now`` moves every second, so it only counts per 30 s.
        stamp = hashlib.sha1(json.dumps({**data, "now": data["now"] // 30}, sort_keys=True, default=str)
                             .encode()).hexdigest()
        resp = jsonify(data)
        resp.set_etag(stamp)
        resp.headers["Cache-Control"] = "no-cache"
        return resp.make_conditional(request)

    @app.route("/api/history")
    def api_history():
        kind = request.args.get("kind", "node")
        name = request.args.get("name", "")
        if kind not in ("node", "guest", "host") or not re.fullmatch(r"[\w.-]{1,64}", name):
            return jsonify({"error": "invalid parameters"}), 400
        try:
            hours = int(request.args.get("hours", 24))
        except ValueError:
            hours = 24
        return jsonify({"points": history.series(kind, name, hours)})

    @app.route("/api/app-history")
    def api_app_history():
        iid = request.args.get("id", "")[:120]
        return jsonify({"ms": history.app_ms(iid), "uptime": history.uptime().get(iid)})

    @app.route("/api/speedtest", methods=["POST"])
    def api_speedtest():
        if request.headers.get("X-Labdash") != "1":
            return jsonify({"error": "invalid request"}), 400
        if not speed.trigger():
            return jsonify({"error": "speed test is off, running or was just run"}), 429
        return jsonify({"ok": True})

    @app.route("/api/events")
    def api_events():
        return jsonify({"events": history.events()})

    @app.route("/api/timeline")
    def api_timeline():
        items = timeline.merge(history.events(1000), history.actions(500), limit=1000)
        term = request.args.get("about", "")
        return jsonify({"items": (timeline.about(items, term)[:100] if term else items[:300])})

    @app.route("/api/capacity")
    def api_capacity():
        try:
            ram, disk = float(request.args.get("ram", 2)), float(request.args.get("disk", 8))
        except ValueError:
            return jsonify({"error": "ram and disk must be numbers"}), 400
        if not (0 < ram <= 512 and 0 < disk <= 8192):
            return jsonify({"error": "unreasonable size"}), 400
        snap = monitor.get()["summary"] or {"nodes": [], "guests": []}
        return jsonify({"ram": ram, "disk": disk, "nodes": capacity.fit(snap["nodes"], snap["guests"], ram, disk)})

    @app.route("/api/export.json")
    def export_json():
        return jsonify(build_status())

    @app.route("/api/export.md")
    def export_md():
        return Response(to_markdown(build_status()), mimetype="text/markdown",
                        headers={"Content-Disposition": "attachment; filename=homelab.md"})

    def _csrf_ok():
        return request.headers.get("X-Labdash") == "1"

    def beat_hook(name, ok, msg):
        # a restore test reports through the heartbeat "restore-test": success resets the restore reminder
        if name == "restore-test":
            if ok:
                settings.restore_tested()
            history.add_event("Restore test " + ("passed" if ok else "FAILED"), msg[:200], "system")

    routes_ops.register(app, heartbeats, reminders, sites, _csrf_ok, history, beat_hook)
    pwa.register(app)

    @app.route("/api/apps", methods=["POST"])
    def api_apps():
        if not _csrf_ok():
            return jsonify({"error": "invalid request"}), 400
        body = request.get_json(silent=True) or {}
        op = body.get("op")
        try:
            if op == "add":
                apps.add(body.get("group"), body.get("name"), body.get("link"), body.get("icon", ""), body.get("desc", ""))
            elif op == "remove" and isinstance(body.get("id"), str):
                apps.remove(body["id"])
            elif op in ("fav", "unfav") and isinstance(body.get("id"), str):
                apps.set_favorite(body["id"], op == "fav")
            elif op == "order":
                apps.set_order(body.get("ids"))
            elif op == "widgets":
                apps.set_widget_prefs(body.get("order"), body.get("hidden"))
            elif op == "restore":
                apps.restore_hidden()
            else:
                return jsonify({"error": "unknown operation"}), 400
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
        return jsonify({"ok": True})

    @app.route("/api/widget-action", methods=["POST"])
    def widget_action():
        if not _csrf_ok():
            return jsonify({"error": "invalid request"}), 400
        body = request.get_json(silent=True) or {}
        try:
            done = widgets.run_action(str(body.get("widget")), str(body.get("action")))
        except Exception as e:  # noqa: BLE001 - report any upstream failure to the UI
            return jsonify({"error": f"action failed: {e.__class__.__name__}"}), 502
        return (jsonify({"ok": True}) if done else (jsonify({"error": "unknown action"}), 404))

    @app.route("/api/action", methods=["POST"])
    def action():
        if not actions_on:
            return jsonify({"error": "actions are disabled"}), 403
        if request.headers.get("X-Labdash") != "1":
            return jsonify({"error": "invalid request"}), 400
        body = request.get_json(silent=True) or {}
        try:
            gid = int(body.get("id"))
        except (TypeError, ValueError):
            return jsonify({"error": "invalid id"}), 400
        error, code = run_power(gid, body.get("action"), "the dashboard")
        return (jsonify({"error": error}), code) if error else jsonify({"ok": True})

    def run_power(gid, act_name, source):
        """Run a power action after all checks. Returns (error message or None, HTTP status)."""
        if not actions_on:
            return "actions are disabled", 403
        if act_name not in allowed_actions or gid in protected:
            return "action not allowed", 403
        now = time.time()
        action_log[:] = [t for t in action_log if now - t < 60]
        if len(action_log) >= 5:
            return "too many actions, please wait", 429
        # Node and type always come from the server-side snapshot, never from the client.
        guest = next((g for g in (monitor.get()["summary"] or {"guests": []})["guests"] if g["id"] == gid), None)
        if not guest:
            return "unknown VM or container", 404
        kind = "qemu" if guest["type"] == "VM" else "lxc"
        target = f"{guest['name']} ({gid})"
        try:
            action_client.post(f"/nodes/{guest['node']}/{kind}/{gid}/status/{act_name}")
        except ProxmoxError as e:
            history.add_action(source, act_name, target, False, e)
            return str(e), 502
        action_log.append(now)
        history.add_action(source, act_name, target)
        alerts.send(f"Action executed: {act_name}", f"{guest['name']} ({guest['type']} {gid}) via {source}.", "info")
        return None, 200

    mwindow = maint_window.Window(run_power, lambda: (monitor.get()["summary"] or {"guests": []})["guests"], settings, history, protected)

    @app.route("/api/maintenance-window", methods=["GET", "POST"])
    def api_maintenance_window():
        if request.method == "GET":
            return jsonify({"enabled": actions_on, **mwindow.status()})
        if not _csrf_ok():
            return jsonify({"error": "invalid request"}), 400
        if not actions_on or "reboot" not in allowed_actions:
            return jsonify({"error": "actions are disabled"}), 403
        body = request.get_json(silent=True) or {}
        error = mwindow.start(body.get("ids") or [], body.get("minutes", 30))
        return (jsonify({"error": error}), 400) if error else jsonify({"ok": True})

    def telegram_button(data):
        act_name, _, gid = data.partition(":")
        if act_name not in ("start", "reboot") or not gid.isdigit():
            return "Unknown button"
        error, _code = run_power(int(gid), act_name, "Telegram")
        return f"Failed: {error}" if error else f"{act_name} sent to {gid}"

    bcfg = cfg.get("backup_now") or {}
    backup_on = bool(actions_on and bcfg.get("enabled") and bcfg.get("storage"))
    backup_log = []

    @app.route("/api/backups")
    def api_backups():
        snap = monitor.get()
        guests = (snap["summary"] or {"guests": []})["guests"]
        out = backup_info.overview(monitor.inventory, guests, monitor.storages, monitor.jobs,
                                   alerts.expected_stopped, int(time.time()),
                                   offsite=list((cfg.get("backups") or {}).get("offsite_storages") or []))
        out.update(runs=monitor.runs, now=int(time.time()), backup_now=backup_on, copies=monitor.facts["copies"],
                   copies_ts=monitor.facts["copies_ts"], restore_tested=settings.data["restore_tested"],
                   restore_days=alerts.restore_days, offsite_on=bool((cfg.get("backups") or {}).get("offsite_storages")))
        return jsonify(out)

    @app.route("/api/backup", methods=["POST"])
    def api_backup():
        if not _csrf_ok():
            return jsonify({"error": "invalid request"}), 400
        if not backup_on:
            return jsonify({"error": "backup on demand is disabled"}), 403
        try:
            gid = int((request.get_json(silent=True) or {}).get("id"))
        except (TypeError, ValueError):
            return jsonify({"error": "invalid id"}), 400
        guest = next((g for g in (monitor.get()["summary"] or {"guests": []})["guests"] if g["id"] == gid), None)
        if not guest:
            return jsonify({"error": "unknown VM or container"}), 404
        now = time.time()
        backup_log[:] = [t for t in backup_log if now - t < 600]
        if len(backup_log) >= 3:
            return jsonify({"error": "three backups started in ten minutes, please wait"}), 429
        try:
            # remove=0: starting a backup from the dashboard never prunes older archives
            action_client.post(f"/nodes/{guest['node']}/vzdump",
                               {"vmid": gid, "storage": bcfg["storage"], "mode": "snapshot", "compress": "zstd",
                                "remove": 0})
        except ProxmoxError as e:
            history.add_action("the dashboard", "backup", f"{guest['name']} ({gid})", False, e)
            return jsonify({"error": str(e)}), 502
        backup_log.append(now)
        history.add_action("the dashboard", "backup", f"{guest['name']} ({gid})", True, bcfg["storage"])
        alerts.send("Backup started", f"{guest['name']} ({gid}) to {bcfg['storage']}.", "info")
        return jsonify({"ok": True})

    helper = HostHelper(cfg.get("host_helper"))
    helper_on = actions_on and helper.enabled
    wake_targets = wol.targets(cfg.get("wake"))
    schedules = Schedules(cfg.get("schedules_file", "schedules.json"))

    def find_guest(gid):
        return next((g for g in (monitor.get()["summary"] or {"guests": []})["guests"] if g["id"] == gid), None)

    @app.route("/api/control")
    def api_control():
        guests = (monitor.get()["summary"] or {"guests": []})["guests"]
        return jsonify({
            "helper": helper_on, "actions": actions_on, "wake": sorted(wake_targets) if actions_on else [],
            "guests": [{"id": g["id"], "name": g["name"], "type": g["type"], "running": g["running"],
                        "protected": g["id"] in protected, "updates": monitor.facts["updates"].get(str(g["id"]))}
                       for g in sorted(guests, key=lambda g: g["id"])],
            "schedules": schedules.list(), "reboot": actions_on and "reboot" in allowed_actions,
            "log": history.actions()})

    @app.route("/api/helper", methods=["POST"])
    def api_helper():
        if not _csrf_ok():
            return jsonify({"error": "invalid request"}), 400
        if not helper_on:
            return jsonify({"error": "the host helper is not set up"}), 403
        body = request.get_json(silent=True) or {}
        op = body.get("op")
        if op not in ("units", "logs", "restart", "update", "job"):
            return jsonify({"error": "unknown operation"}), 400
        try:
            gid = int(body.get("id"))
        except (TypeError, ValueError):
            return jsonify({"error": "invalid id"}), 400
        guest = find_guest(gid)
        if not guest or guest["type"] == "VM":
            return jsonify({"error": "unknown container"}), 404
        changes = op in ("restart", "update")
        words = [op, gid] + ([str(body.get("unit"))] if op in ("logs", "restart") else [])
        target = f"{guest['name']} ({gid})" + (f" {body.get('unit')}" if op == "restart" else "")
        if changes:
            if gid in protected:
                return jsonify({"error": "this guest is protected"}), 403
            now = time.time()
            action_log[:] = [t for t in action_log if now - t < 60]
            if len(action_log) >= 5:
                return jsonify({"error": "too many actions, please wait"}), 429
            action_log.append(now)
        try:
            out = helper.call(*words)
        except HelperError as e:
            if changes:
                history.add_action("the dashboard", op, target, False, e)
            return jsonify({"error": str(e)}), 502
        if changes:
            history.add_action("the dashboard", op, target)
            alerts.send(f"Action executed: {op}", target + " via the dashboard.", "info")
        return jsonify(out)

    @app.route("/api/wake", methods=["POST"])
    def api_wake():
        if not _csrf_ok():
            return jsonify({"error": "invalid request"}), 400
        target = wake_targets.get(str((request.get_json(silent=True) or {}).get("name")))
        if not actions_on or not target:
            return jsonify({"error": "unknown machine"}), 404
        try:
            wol.wake(target)
        except OSError as e:
            history.add_action("the dashboard", "wake", str(target["name"]), False, e)
            return jsonify({"error": "could not send the wake packet"}), 502
        history.add_action("the dashboard", "wake", str(target["name"]))
        return jsonify({"ok": True})

    @app.route("/api/schedule", methods=["POST"])
    def api_schedule():
        if not _csrf_ok():
            return jsonify({"error": "invalid request"}), 400
        if not actions_on or "reboot" not in allowed_actions:
            return jsonify({"error": "actions are disabled"}), 403
        body = request.get_json(silent=True) or {}
        try:
            if body.get("op") == "add":
                gid = int(body.get("guest"))
                if gid in protected or not find_guest(gid):
                    return jsonify({"error": "this guest cannot be scheduled"}), 403
                schedules.add(gid, body.get("time"), body.get("day", -1))
                history.add_action("the dashboard", "schedule added", f"guest {gid} at {body.get('time')}")
            elif body.get("op") == "remove":
                schedules.remove(body.get("id"))
                history.add_action("the dashboard", "schedule removed", f"schedule {body.get('id')}")
            else:
                return jsonify({"error": "unknown operation"}), 400
        except (TypeError, ValueError) as e:
            return jsonify({"error": str(e)}), 400
        return jsonify({"ok": True})

    def run_schedules(now=None):
        for gid in schedules.due(now):
            guest = find_guest(gid)
            if not guest or not guest["running"]:
                history.add_action("schedule", "reboot", f"guest {gid}", False, "skipped: not running")
                continue
            error, _code = run_power(gid, "reboot", "schedule")
            if error:
                alerts.send("Scheduled reboot failed", f"{guest['name']} ({gid}): {error}", "warn")

    monitor.hooks.append(run_schedules)
    monitor.hooks.append(lambda: alerts.evaluate_widgets(widgets.get()))
    monitor.hooks.append(lambda: alerts.evaluate_house(widgets.get(), outside.get()))

    def record_usage():
        summary = monitor.get()["summary"]
        if summary:
            usage.record_guests(summary["guests"])
            usage.record_wear((monitor.facts.get("health") or {}).get("smart"))
        usage.record_players(widgets.get())
        usage.record_internet(usage_mod.internet_up())
        usage.prune()
    usage = usage_mod.Usage(history)
    monitor.hooks.append(record_usage)

    media = Media(widgets, cfg.get("media"))
    outside = Outside(cfg.get("outside"))

    @app.route("/api/outside")
    def api_outside():
        return jsonify(outside.get())

    @app.route("/api/media")
    def api_media():
        out = media.overview()
        out.update(can_approve=auth.enabled(cfg), now_ts=int(time.time()))
        return jsonify(out)

    @app.route("/api/poster/<item>")
    def api_poster(item):
        found = media.poster(item)
        if not found:
            return Response(status=404)
        return Response(found[0], mimetype=found[1], headers={"Cache-Control": "private, max-age=86400"})

    @app.route("/api/media/request", methods=["POST"])
    def api_media_request():
        if not _csrf_ok():
            return jsonify({"error": "invalid request"}), 400
        if not auth.enabled(cfg):
            return jsonify({"error": "approving needs a login on Labdash"}), 403
        body = request.get_json(silent=True) or {}
        title = str(body.get("title"))[:100]
        try:
            media.decide(body.get("id"), body.get("op"))
        except (TypeError, ValueError):
            return jsonify({"error": "invalid request"}), 400
        except Exception as e:  # noqa: BLE001 - report any upstream failure to the UI
            history.add_action("the dashboard", f"request {body.get('op')}", title, False, e.__class__.__name__)
            return jsonify({"error": f"Seerr refused: {e.__class__.__name__}"}), 502
        history.add_action("the dashboard", f"request {body.get('op')}", title)
        return jsonify({"ok": True})

    icons = Icons()
    family = cfg.get("family") or {}

    @app.route("/api/icon")
    def api_icon():
        address = apps.address(request.args.get("id", "")[:120])
        found = icons.get(address) if address and cfg.get("app_icons", True) else None
        if not found:
            return Response(status=404, headers={"Cache-Control": "private, max-age=3600"})
        return Response(found[0], mimetype=found[1], headers={"Cache-Control": "private, max-age=86400",
                                                              "X-Content-Type-Options": "nosniff"})

    @app.route("/family")
    def family_page():
        return render_template("family.html")

    @app.route("/api/family")
    def api_family():
        """Only what the family needs: chosen apps and new things to watch. Nothing about the servers."""
        names = family.get("apps")
        groups = family.get("groups") or ["Media"]
        shown = [{"name": i["name"], "link": i["link"], "desc": i["desc"], "icon": i["icon"], "ok": i["ok"]}
                 for g in apps.get() for i in g["items"]
                 if i["link"] and (i["name"] in names if names else g["group"] in groups)]
        found = media.overview(("recent",))["recent"] or []
        return jsonify({"apps": shown, "recent": [{"title": r["title"], "image": r["image"]} for r in found]})

    @app.route("/api/push", methods=["POST"])
    def api_push():
        if not _csrf_ok():
            return jsonify({"error": "invalid request"}), 400
        if not push.enabled or not auth.enabled(cfg):
            return jsonify({"error": "push notifications are not enabled"}), 403
        body = request.get_json(silent=True) or {}
        try:
            if body.get("op") == "subscribe":
                push.subscribe(body.get("subscription"))
            elif body.get("op") == "unsubscribe":
                push.unsubscribe(str(body.get("endpoint")))
            elif body.get("op") == "test":
                push.send("Labdash", "Test notification")
            else:
                return jsonify({"error": "unknown operation"}), 400
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
        return jsonify({"ok": True})

    versions = VersionCheck(cfg.get("update"), __version__)

    def lockout(ip, count):
        alerts.send("Failed sign-ins on Labdash", f"{count} failed attempts from {ip}; that address is paused "
                    "for five minutes.", "warn", critical=True)

    app.config["on_lockout"] = lockout

    def on_login(ok, who, ip, agent, via):
        first = history.add_login(ok, who, ip, agent, via)
        if first and len(history.logins(2)) > 1:       # the very first sign-in ever is not news
            alerts.send("New sign-in address", f"{who} signed in from {ip} for the first time.", "info")

    app.config["on_login"] = on_login

    def net_hook(net):
        if net and net.get("ts"):
            alerts.evaluate_net(net, lan.update(net.get("lan"), int(time.time())) if net.get("lan") else [])

    monitor.net_hook = net_hook

    @app.route("/api/lan/accept", methods=["POST"])
    def api_lan_accept():
        if not _csrf_ok():
            return jsonify({"error": "invalid request"}), 400
        try:
            lan.accept((request.get_json(silent=True) or {}).get("mac", ""), int(time.time()))
        except ValueError as e:
            return jsonify({"error": str(e)}), 400
        history.add_action("the dashboard", "accept device", str((request.get_json(silent=True) or {}).get("mac", ""))[:17])
        return jsonify({"ok": True})

    @app.route("/metrics")
    def metrics():
        return Response(prom.render(build_status()), mimetype="text/plain; version=0.0.4")

    @app.route("/api/security")
    def api_security():
        out = sec_feed.get()
        out["web"] = web_watch.get()
        out["security_updates"] = {str(k): v for k, v in monitor.facts.get("security", {}).items() if v}
        out["names"] = {str(k): v for k, v in alerts.guest_names.items()}
        out["notes"] = [{"name": u["name"], "latest": u["latest"], "current": u["current"], "notes": u.get("notes", ""),
                         "url": u.get("url", ""), "security": u.get("security", False)}
                        for u in update_checker.get() if u.get("behind")]
        return jsonify(out)

    @app.route("/api/logins")
    def api_logins():
        return jsonify({"logins": history.logins(30), "auth": auth.enabled(cfg)})

    @app.route("/api/sessions/revoke", methods=["POST"])
    def api_revoke_sessions():
        if not _csrf_ok():
            return jsonify({"error": "invalid request"}), 400
        fn = app.config.get("revoke_sessions")
        if not fn:
            return jsonify({"error": "needs a login on Labdash"}), 403
        fn()
        history.add_event("Signed out everywhere", "All browser sessions were revoked.", "system")
        return jsonify({"ok": True})

    def restart_soon():
        # a failing exit makes systemd start the service again, which reads the new settings
        threading.Timer(1.0, lambda: app.labdash.restart()).start()

    data_files = {"apps": apps.store_path, "alert_settings": cfg.get("alert_settings_file", "alert_settings.json"),
                  "schedules": cfg.get("schedules_file", "schedules.json")}

    @app.route("/api/maintenance")
    def api_maintenance():
        return jsonify({"version": versions.state(), "upgrade": bool(helper_on), "editable": auth.enabled(cfg),
                        "text": uiconfig.current_text(cfg) if auth.enabled(cfg) else "",
                        "overridden": uiconfig.read(ui_file) is not None,
                        "two_factor": bool((cfg.get("auth") or {}).get("totp_secret"))})

    @app.route("/api/config/backup")
    def api_config_backup():
        if not auth.enabled(cfg):
            return jsonify({"error": "needs a login on Labdash"}), 403
        out = {"labdash_backup": 1, "version": __version__, "edited": uiconfig.read(ui_file),
               "config_without_secrets": uiconfig.redact(base_cfg), "data": {}}
        for name, path in data_files.items():
            try:
                with open(path, encoding="utf-8") as f:
                    out["data"][name] = json.load(f)
            except (OSError, ValueError):
                pass
        return Response(json.dumps(out, indent=1, ensure_ascii=False), mimetype="application/json",
                        headers={"Content-Disposition": "attachment; filename=labdash-backup.json"})

    @app.route("/api/config", methods=["POST"])
    def api_config():
        if not _csrf_ok():
            return jsonify({"error": "invalid request"}), 400
        if not auth.enabled(cfg):
            return jsonify({"error": "needs a login on Labdash"}), 403
        if (request.content_length or 0) > 512 * 1024:
            return jsonify({"error": "too large"}), 413
        body = request.get_json(silent=True) or {}
        op = body.get("op")
        try:
            if op == "save":
                uiconfig.write(ui_file, str(body.get("text", "")))
            elif op == "reset":
                uiconfig.write(ui_file, None)
            elif op == "restore":
                restore(body.get("backup"))
            else:
                return jsonify({"error": "unknown operation"}), 400
        except (ValueError, OSError) as e:
            return jsonify({"error": str(e)}), 400
        history.add_action("the dashboard", f"settings {op}", "Labdash")
        restart_soon()
        return jsonify({"ok": True})

    def restore(backup):
        """Put the edited settings and data files from a downloaded backup back. Nothing is written if one is bad."""
        if not isinstance(backup, dict) or backup.get("labdash_backup") != 1 or not isinstance(backup.get("data"), dict):
            raise ValueError("this is not a Labdash backup")
        shapes = {"apps": dict, "alert_settings": dict, "schedules": list}
        found = {k: v for k, v in backup["data"].items() if k in shapes}
        if any(not isinstance(v, shapes[k]) for k, v in found.items()):
            raise ValueError("the backup is damaged")
        edited = backup.get("edited")
        if edited is not None:
            uiconfig.parse(str(edited))
        for name, value in found.items():
            path = data_files[name]
            if os.path.exists(path):
                os.replace(path, path + ".bak")
            with open(path, "w", encoding="utf-8") as f:
                json.dump(value, f, indent=1, ensure_ascii=False)
        uiconfig.write(ui_file, None if edited is None else str(edited))

    @app.route("/api/upgrade", methods=["POST"])
    def api_upgrade():
        if not _csrf_ok():
            return jsonify({"error": "invalid request"}), 400
        if not helper_on:
            return jsonify({"error": "the host helper is not set up"}), 403
        if not versions.state()["newer"]:
            return jsonify({"error": "there is no newer version"}), 409
        try:
            out = helper.call("upgrade")
        except HelperError as e:
            history.add_action("the dashboard", "upgrade", "Labdash", False, e)
            return jsonify({"error": str(e)}), 502
        history.add_action("the dashboard", "upgrade", "Labdash", True, out.get("version", ""))
        return jsonify(out)

    alerts.controllable = lambda gid: actions_on and gid not in protected
    telegram.handler = telegram_button

    alerts.snooze_url = cfg.get("public_url")
    alerts.snooze_secret = auth_mod._secret_key({}, os.path.join(os.path.dirname(os.path.abspath(cfg.get("alert_settings_file", "alert_settings.json"))), ".snooze_key")) \
        if cfg.get("public_url") else ""

    @app.route("/snooze", methods=["GET", "POST"])
    def snooze_page():
        token = request.values.get("t", "")
        found = snooze.check(alerts.snooze_secret, token) if alerts.snooze_secret else None
        page = ('<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Labdash</title>'
                '<body style="font-family:system-ui;background:#0b0f14;color:#e8eef5;display:grid;place-items:center;min-height:100vh;margin:0">'
                '<div style="background:#151d27;border:1px solid #243042;border-radius:16px;padding:28px;max-width:380px">%s</div>')
        if not found:
            return Response(page % "<h2>Link expired</h2><p>This snooze link is not valid any more. Use the Alerts tab instead.</p>", 400, mimetype="text/html")
        keys, minutes = found
        if request.method == "POST":
            for k in keys:
                try:
                    settings.mute(k, minutes)
                except ValueError:
                    pass
            history.add_event("Alert snoozed", f"{', '.join(keys)} for {minutes} min", "system")
            return Response(page % f"<h2>Snoozed</h2><p>Muted for {minutes // 60} hours.</p><p><a style='color:#4c9aff' href='/'>Dashboard</a></p>", mimetype="text/html")
        from html import escape
        return Response(page % ("<h2>Snooze this alert?</h2><p>" + escape(", ".join(keys)) + f" for {minutes // 60} hours.</p>"
                                '<form method="post"><input type="hidden" name="t" value="' + escape(token, quote=True) +
                                '"><button style="font-size:16px;padding:12px 20px;border:0;border-radius:10px;background:#4c9aff;color:#fff;font-weight:600">Snooze</button></form>'),
                        mimetype="text/html")

    cfg_path = cfg.get("_config_path")
    editor_on = bool((cfg.get("config_editor") or {}).get("enabled") and cfg_path and auth_mod.enabled(cfg))

    def dry_build(c):
        """Build the whole app from a candidate config in memory, with every file in a scratch directory."""
        import tempfile
        scratch = tempfile.mkdtemp()
        for k in list(c):
            if k.endswith("_file") or k == "apps_store":
                c[k] = os.path.join(scratch, k)
        for k in ("discord", "telegram", "push", "speedtest"):
            c.pop(k, None)
        c.pop("_config_path", None)
        create_app(c, history_path=":memory:")

    def read_cfg():
        with open(cfg_path, encoding="utf-8") as f:
            return f.read()

    @app.route("/api/configfile", methods=["GET", "POST"])
    def api_configfile():
        if not editor_on:
            return jsonify({"enabled": False}), 200 if request.method == "GET" else 403
        current = read_cfg()
        masked, secrets = cfgedit.mask(current)
        if request.method == "GET":
            return jsonify({"enabled": True, "text": masked, "backup": bool(cfgedit.latest_backup(cfg_path))})
        if not _csrf_ok():
            return jsonify({"error": "invalid request"}), 400
        body = request.get_json(silent=True) or {}
        op = body.get("op")
        if op == "rollback":
            backup = cfgedit.latest_backup(cfg_path)
            if not backup:
                return jsonify({"error": "there is no earlier version"}), 404
            with open(backup, encoding="utf-8") as f:
                text = f.read()
        else:
            text, err = cfgedit.unmask(str(body.get("text", "")), secrets)
            if err:
                return jsonify({"ok": False, "problems": [err]}), 200
        problems = cfgedit.check(text, dry_build)
        new_masked = cfgedit.mask(text)[0]
        out = {"ok": not problems, "problems": problems, "diff": cfgedit.diff(masked, new_masked)}
        if op == "check" or problems:
            return jsonify(out)
        if op not in ("save", "rollback"):
            return jsonify({"error": "unknown operation"}), 400
        if text.strip() == current.strip():
            return jsonify({**out, "unchanged": True})
        cfgedit.write(cfg_path, text)
        history.add_action("the dashboard", "config " + op, "config.yaml", True, f"{out['diff'].count(chr(10))} diff lines")
        history.add_event("Configuration " + ("rolled back" if op == "rollback" else "saved"), "Labdash restarts to apply it.", "system")
        restart_soon()
        return jsonify({**out, "saved": True})

    @app.route("/api/alert-settings", methods=["POST"])
    def api_alert_settings():
        if not _csrf_ok():
            return jsonify({"error": "invalid request"}), 400
        body = request.get_json(silent=True) or {}
        try:
            if body.get("op") == "save":
                settings.update(body)
            elif body.get("op") == "mute":
                settings.mute(body.get("key"), max(0, min(int(body.get("minutes") or 0), 60 * 24 * 30)))
            elif body.get("op") == "maintenance":
                settings.set_maintenance(int(body.get("minutes") or 0))
                minutes = int(body.get("minutes") or 0)
                history.add_event("Maintenance mode " + (f"on for {minutes} min" if minutes > 0 else "off"), "", "system")
            elif body.get("op") == "restore_tested":
                settings.restore_tested()
            elif body.get("op") == "unmute":
                settings.unmute(str(body.get("key")))
            else:
                return jsonify({"error": "unknown operation"}), 400
        except (TypeError, ValueError) as e:
            return jsonify({"error": str(e)}), 400
        return jsonify({"ok": True, "settings": settings.public()})

    def start_background():
        """Start all background workers (discovery, checks, notifications, monitoring)."""
        discovery.start()
        checker.start()
        apps.start()
        widgets.start()
        hosts.start()
        certs.start()
        sites.start()
        update_checker.start()
        sec_feed.start()
        outside.start()
        web_watch.start()
        dns_checker.start()
        notifier.start()
        monitor.start()
        speed.start()
        if (cfg.get("discord") or {}).get("enabled") and not notifier.enabled:
            print("Discord notifications are disabled: set DISCORD_BOT_TOKEN and check channel_id.")
        if notifier.enabled and notifier.notify_start:
            notifier.send("Labdash started", "Monitoring is active.", "info")

    app.labdash = SimpleNamespace(monitor=monitor, hosts=hosts, discovery=discovery, checker=checker, certs=certs, sites=sites,
                                  history=history, notifier=notifier, alerts=alerts, settings=settings, speed=speed, run_power=run_power, schedules=schedules, media=media, push=push, versions=versions, restart=lambda: os._exit(3),
                                  run_schedules=run_schedules, widgets=widgets, apps=apps,
                                  build_status=build_status, start_background=start_background)
    return app


def main(argv=None):
    """Command-line entry point: load the configuration, start the workers and serve."""
    parser = argparse.ArgumentParser(prog="labdash", description="Labdash - a status dashboard for Proxmox VE.")
    parser.add_argument("-c", "--config", default=os.environ.get("LABDASH_CONFIG", DEFAULT_PATH),
                        help="path to the YAML configuration file (default: %(default)s)")
    parser.add_argument("--version", action="version", version=f"Labdash {__version__}")
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    app = create_app(cfg)
    app.labdash.start_background()
    listen = cfg.get("listen", {})
    host, port = listen.get("host", "127.0.0.1"), listen.get("port", 8080)
    try:
        from waitress import serve
        print(f"Labdash {__version__} listening on http://{host}:{port} (waitress)")
        serve(app, host=host, port=port, threads=int(listen.get("threads", 12)))
    except ImportError:
        app.run(host=host, port=port)


if __name__ == "__main__":
    main()
