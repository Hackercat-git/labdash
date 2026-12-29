"""Heartbeats, maintenance mode, swap alert and uptime of sites and hosts."""
import os
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from labdash.alerts import Alerts
from labdash.alertsettings import AlertSettings
from labdash.heartbeat import Heartbeats
from labdash.monitoring import node_memory
from labdash.proxmox import ProxmoxError


class HeartbeatTests(unittest.TestCase):
    def beats(self, **kw):
        return Heartbeats([{"name": "backup", "every_minutes": 60, "grace_minutes": 10}], token="s3cret", **kw)

    def test_states(self):
        b = self.beats(now=1000)
        self.assertEqual(b.status(now=1100)[0]["state"], "waiting")
        self.assertEqual(b.status(now=1000 + 71 * 60)[0]["state"], "late")      # never reported, past the limit
        b.ping("backup", now=5000)
        self.assertEqual(b.status(now=5000 + 69 * 60)[0]["state"], "ok")
        self.assertEqual(b.status(now=5000 + 71 * 60)[0]["state"], "late")
        b.ping("backup", ok=False, note="disk full", now=6000)
        s = b.status(now=6001)[0]
        self.assertEqual((s["state"], s["note"]), ("failed", "disk full"))

    def test_unknown_name_and_token(self):
        b = self.beats()
        self.assertFalse(b.ping("other"))
        self.assertTrue(b.token_ok("s3cret"))
        self.assertFalse(b.token_ok("nope"))
        self.assertFalse(b.token_ok(None))
        self.assertFalse(Heartbeats([{"name": "x"}], token="").enabled)

    def test_state_survives_a_restart_and_bad_names_are_ignored(self):
        path = os.path.join(tempfile.mkdtemp(), "hb.json")
        a = Heartbeats([{"name": "backup"}, {"name": "../etc"}], path, "t")
        self.assertEqual([e["name"] for e in a.entries], ["backup"])
        a.ping("backup", now=123)
        self.assertEqual(Heartbeats([{"name": "backup"}], path, "t").status(now=124)[0]["last"], 123)


class HeartbeatRouteTests(unittest.TestCase):
    def client(self, token="tok", with_auth=True):
        from labdash.app import create_app
        from werkzeug.security import generate_password_hash
        d = tempfile.mkdtemp()
        cfg = {"proxmox": {"host": "h", "token_id": "a@pve!b", "token_secret": "x"},
               "apps_store": os.path.join(d, "a.json"), "alert_settings_file": os.path.join(d, "s.json"),
               "schedules_file": os.path.join(d, "r.json"), "heartbeat_file": os.path.join(d, "h.json"),
               "heartbeats": [{"name": "backup", "every_minutes": 60}]}
        if with_auth:
            cfg["auth"] = {"username": "admin", "password_hash": generate_password_hash("adm"), "session_secret": "k"}
        with mock.patch.dict(os.environ, {"LABDASH_HEARTBEAT_TOKEN": token}):
            return create_app(cfg, history_path=":memory:").test_client()

    def test_cron_job_reports_with_the_token_header_without_a_login(self):
        c = self.client()
        self.assertEqual(c.post("/api/heartbeat/backup", headers={"X-Token": "tok"}).status_code, 200)
        self.assertEqual(c.post("/api/heartbeat/backup?status=fail&msg=oops", headers={"X-Token": "tok"}).status_code, 200)
        self.assertEqual(c.post("/api/heartbeat/zzz", headers={"X-Token": "tok"}).status_code, 404)

    def test_wrong_missing_or_query_token_is_forbidden(self):
        c = self.client()
        self.assertEqual(c.post("/api/heartbeat/backup").status_code, 403)
        self.assertEqual(c.post("/api/heartbeat/backup", headers={"X-Token": "x"}).status_code, 403)
        self.assertEqual(c.post("/api/heartbeat/backup?token=tok").status_code, 403)     # never accepted in the URL

    def test_feature_is_off_without_a_token(self):
        self.assertEqual(self.client(token="").post("/api/heartbeat/backup", headers={"X-Token": ""}).status_code, 403)


class MaintenanceTests(unittest.TestCase):
    def test_maintenance_window(self):
        s = AlertSettings()
        self.assertEqual(s.maintenance(), 0)
        s.set_maintenance(30, now=1000)
        self.assertEqual(s.maintenance(now=1100), 1000 + 1800)
        self.assertEqual(s.maintenance(now=1000 + 1801), 0)
        s.set_maintenance(30, now=1000)
        s.set_maintenance(0)
        self.assertEqual(s.maintenance(now=1100), 0)

    def test_alerts_are_held_back_but_logged(self):
        sent, events = [], []
        n = SimpleNamespace(send=lambda *a, **k: sent.append(a[0]), enabled=True, notify_start=False)
        hist = SimpleNamespace(add_event=lambda title, text="", level="info", **k: events.append(title))
        s = AlertSettings()
        a = Alerts(n, {}, hist, s)
        a.batch = None
        s.set_maintenance(10)
        a.send("Node offline: pve", "", "bad", critical=True)
        self.assertEqual(sent, [])
        self.assertEqual(events, ["Node offline: pve (muted)"])
        s.set_maintenance(0)
        a.send("Node offline: pve", "", "bad", critical=True)
        self.assertEqual(sent, ["Node offline: pve"])

    def test_maintenance_endpoint(self):
        from labdash.app import create_app
        d = tempfile.mkdtemp()
        app = create_app({"proxmox": {"host": "h", "token_id": "a@pve!b", "token_secret": "x"},
                          "apps_store": os.path.join(d, "a.json"), "alert_settings_file": os.path.join(d, "s.json"),
                          "schedules_file": os.path.join(d, "r.json")}, history_path=":memory:")
        c = app.test_client()
        r = c.post("/api/alert-settings", json={"op": "maintenance", "minutes": 45}, headers={"X-Labdash": "1"})
        self.assertGreater(r.get_json()["settings"]["maintenance_until"], time.time())
        r = c.post("/api/alert-settings", json={"op": "maintenance", "minutes": 0}, headers={"X-Labdash": "1"})
        self.assertEqual(r.get_json()["settings"]["maintenance_until"], 0)


class AlertRuleTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        n = SimpleNamespace(send=lambda *a, **k: self.sent.append(a[0]), enabled=True, notify_start=False)
        self.a = Alerts(n, {"alerts": {"swap_percent": 70}}, None, SimpleNamespace(
            muted=lambda keys: False, quiet=lambda: False, maintenance=lambda: 0))
        self.a.batch = None

    def summary(self, used):
        return {"nodes": [{"name": "pve", "online": True, "swap_used": used, "swap_total": 100}],
                "guests": [{"name": "geotest", "node": "pve", "running": True, "mem_used": 8e9},
                           {"name": "arr", "node": "pve", "running": True, "mem_used": 1e9}]}

    def test_swap_alert_needs_three_polls_and_names_the_biggest_guest(self):
        for _ in range(2):
            self.a.evaluate_memory(self.summary(90))
        self.assertEqual(self.sent, [])
        self.a.evaluate_memory(self.summary(90))
        self.assertEqual(self.sent, ["Swap almost full: pve"])
        self.a.evaluate_memory(self.summary(90))
        self.assertEqual(len(self.sent), 1)                     # cooldown

    def test_swap_below_threshold_resets_the_count(self):
        self.a.evaluate_memory(self.summary(90))
        self.a.evaluate_memory(self.summary(10))
        self.a.evaluate_memory(self.summary(90))
        self.a.evaluate_memory(self.summary(90))
        self.assertEqual(self.sent, [])

    def test_heartbeat_alert_and_recovery(self):
        beat = lambda state: [{"name": "backup", "state": state, "note": ""}]
        self.a.evaluate_heartbeats(beat("ok"))
        self.a.evaluate_heartbeats(beat("late"))
        self.a.evaluate_heartbeats(beat("late"))
        self.assertEqual(self.sent, ["Job problem: backup"])
        self.a.evaluate_heartbeats(beat("ok"))
        self.assertEqual(self.sent[-1], "Job OK again: backup")

    def test_node_memory_reads_swap_and_skips_failures(self):
        client = mock.Mock()
        client._get.side_effect = [{"swap": {"used": 7, "total": 8}}, ProxmoxError("nope")]
        self.assertEqual(node_memory(client, ["pve", "backupnode"]), {"pve": {"swap_used": 7, "swap_total": 8}})


class UptimeTests(unittest.TestCase):
    def test_sites_and_hosts_get_uptime_figures(self):
        from labdash.history import History
        h = History(":memory:")
        h.record_apps([{"id": "site:example.com", "ok": True, "ms": None}, {"id": "host:mac", "ok": False, "ms": None}])
        h.record_apps([{"id": "site:example.com", "ok": True, "ms": None}, {"id": "host:mac", "ok": True, "ms": 5}])
        up = h.uptime()
        self.assertEqual(up["site:example.com"]["d30"], 100.0)
        self.assertEqual(up["host:mac"]["d30"], 50.0)


if __name__ == "__main__":
    unittest.main()
