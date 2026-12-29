import os
import tempfile
import time
import unittest
from types import SimpleNamespace

from werkzeug.security import generate_password_hash

from labdash import cfgedit, prom
from labdash.alerts import Alerts
from labdash.alertsettings import AlertSettings
from labdash.app import create_app
from labdash.history import History

CONFIG = '''proxmox:
  host: 10.0.0.1
  token_id: "a@pve!b"
  token_secret: "super-secret-value"   # keep
auth: {username: admin, password_hash: "%s", session_secret: sess}
discord: {enabled: false, bot_token_env: DISCORD_TOKEN}
widgets:
- {name: T, type: tailscale, key_env: TS_KEY}
- name: Mine
  type: immich
  key: plain-api-key
refresh_seconds: 15
config_editor: {enabled: true}
'''


class MaskTests(unittest.TestCase):
    def test_secrets_are_hidden_and_restored_exactly(self):
        masked, secrets = cfgedit.mask(CONFIG)
        for secret in ("super-secret-value", "plain-api-key", "secret: sess"):
            self.assertNotIn(secret, masked)
        self.assertIn("token_id: \"a@pve!b\"", masked)             # ids and *_env names are not secrets
        self.assertIn("key_env: TS_KEY", masked)
        self.assertIn("# keep", masked)                              # comments survive
        text, err = cfgedit.unmask(masked, secrets)
        self.assertEqual((text, err), (CONFIG, None))

    def test_edit_around_a_secret_keeps_it(self):
        masked, secrets = cfgedit.mask(CONFIG)
        text, _ = cfgedit.unmask(masked.replace("refresh_seconds: 15", "refresh_seconds: 30"), secrets)
        self.assertIn("super-secret-value", text)
        self.assertIn("refresh_seconds: 30", text)

    def test_unknown_placeholder_is_an_error(self):
        _, err = cfgedit.unmask("token_secret: «hidden:99»", ["x"])
        self.assertEqual(err, "unknown placeholder in the text")

    def test_diff(self):
        self.assertIn("+b: 2", cfgedit.diff("a: 1", "a: 1\nb: 2"))
        self.assertEqual(cfgedit.diff("a: 1", "a: 1"), "")


class CheckTests(unittest.TestCase):
    def test_problems(self):
        self.assertTrue(cfgedit.check("a: [1")[0].startswith("not valid YAML"))
        self.assertEqual(cfgedit.check("- 1"), ["the file must be a mapping of settings"])
        self.assertIn("missing keys under 'proxmox': token_id, token_secret", cfgedit.check("proxmox: {host: x}")[0])
        self.assertIn("auth", cfgedit.check("listen: {host: 0.0.0.0}")[0])
        self.assertEqual(cfgedit.check("refresh_seconds: 5"), [])

    def test_build_failure_is_reported(self):
        def boom(c):
            raise KeyError("nope")
        self.assertIn("does not start", cfgedit.check("refresh_seconds: 5", boom)[0])

    def test_write_keeps_backup_and_prunes(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "config.yaml")
        open(p, "w").write("a: 1\n")
        for i in range(8):
            time.sleep(0.01)
            with open(p) as f:
                cur = f.read()
            cfgedit.write(p, cur + f"b{i}: 1\n")
        backups = [f for f in os.listdir(d) if ".bak-ui-" in f]
        self.assertLessEqual(len(backups), 5)
        self.assertTrue(cfgedit.latest_backup(p))
        self.assertTrue(open(p).read().endswith("b7: 1\n"))


class EditorApiTests(unittest.TestCase):
    def setup_app(self, enabled=True):
        d = tempfile.mkdtemp()
        self.path = os.path.join(d, "config.yaml")
        text = CONFIG % generate_password_hash("adm")
        if not enabled:
            text = text.replace("config_editor: {enabled: true}", "")
        open(self.path, "w").write(text)
        import yaml
        cfg = yaml.safe_load(text)
        cfg["_config_path"] = self.path
        cfg["proxmox"] = {}                                   # no real Proxmox in tests
        for k in ("apps_store", "alert_settings_file", "schedules_file", "reminders_file", "sites_extra_file"):
            cfg[k] = os.path.join(d, k)
        cfg.pop("widgets", None)
        app = create_app(cfg, history_path=":memory:")
        app.labdash.restart = lambda: None
        c = app.test_client()
        c.post("/login", data={"username": "admin", "password": "adm"})
        return app, c

    H = {"X-Labdash": "1"}

    def test_get_masks_secrets(self):
        _, c = self.setup_app()
        r = c.get("/api/configfile").get_json()
        self.assertTrue(r["enabled"])
        self.assertNotIn("super-secret-value", r["text"])
        self.assertNotIn("plain-api-key", r["text"])

    def test_disabled_by_default(self):
        _, c = self.setup_app(enabled=False)
        self.assertFalse(c.get("/api/configfile").get_json()["enabled"])
        self.assertEqual(c.post("/api/configfile", json={"op": "save", "text": "a: 1"}, headers=self.H).status_code, 403)

    def test_check_save_and_rollback(self):
        _, c = self.setup_app()
        text = c.get("/api/configfile").get_json()["text"]
        edited = text.replace("refresh_seconds: 15", "refresh_seconds: 30")
        r = c.post("/api/configfile", json={"op": "check", "text": edited}, headers=self.H).get_json()
        self.assertTrue(r["ok"], r)
        self.assertIn("+refresh_seconds: 30", r["diff"])
        self.assertIn("refresh_seconds: 15", open(self.path).read())          # a check writes nothing
        saved = c.post("/api/configfile", json={"op": "save", "text": edited}, headers=self.H).get_json()
        self.assertTrue(saved["saved"])
        now = open(self.path).read()
        self.assertIn("refresh_seconds: 30", now)
        self.assertIn("super-secret-value", now)                                # the hidden secret came back
        back = c.post("/api/configfile", json={"op": "rollback"}, headers=self.H).get_json()
        self.assertTrue(back["saved"])
        self.assertIn("refresh_seconds: 15", open(self.path).read())

    def test_invalid_text_is_refused_and_not_written(self):
        _, c = self.setup_app()
        before = open(self.path).read()
        r = c.post("/api/configfile", json={"op": "save", "text": "a: [1"}, headers=self.H).get_json()
        self.assertFalse(r["ok"])
        self.assertEqual(open(self.path).read(), before)

    def test_csrf_header_needed(self):
        _, c = self.setup_app()
        self.assertEqual(c.post("/api/configfile", json={"op": "save", "text": "a: 1"}).status_code, 400)


class PromTests(unittest.TestCase):
    def test_render(self):
        d = {"version": "2.18", "nodes": [{"name": "pve", "online": True, "cpu": 12.5, "mem_used": 1, "mem_total": 2}],
             "guests": [{"id": 102, "name": 'jelly"fin', "type": "CT", "running": False}],
             "apps": [{"name": "Media", "items": [{"name": "Jellyfin", "ok": True, "ms": 30}, {"name": "x", "ok": None}]}],
             "certs": [{"name": "w", "days": None}, {"name": "v", "days": 30}], "temps": {"pve": 81},
             "vulns": {"important": 2, "kev": 1}, "quorum": {"quorate": True}, "heartbeats": [{"name": "j", "state": "late"}]}
        out = prom.render(d)
        self.assertIn('labdash_node_up{node="pve"} 1', out)
        self.assertIn('labdash_guest_running{id="102",name="jelly\\"fin",type="CT"} 0', out)
        self.assertIn('labdash_app_up{app="Jellyfin",group="Media"} 1', out)
        self.assertNotIn('app="x"', out)
        self.assertIn('labdash_cert_days_left{name="v"} 30', out)
        self.assertNotIn('name="w"', out)                         # a missing number is left out, not written as 0
        self.assertIn('labdash_heartbeat_ok{name="j"} 0', out)
        self.assertIn('labdash_vulnerabilities{kind="exploited"} 1', out)
        self.assertEqual(out.count("# TYPE labdash_node_up"), 1)

    def test_metrics_route(self):
        d = tempfile.mkdtemp()
        j = lambda n: os.path.join(d, n)
        c = create_app({"apps_store": j("a"), "alert_settings_file": j("s"), "schedules_file": j("r"), "reminders_file": j("m"),
                        "sites_extra_file": j("x")}, history_path=":memory:").test_client()
        r = c.get("/metrics")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.mimetype.startswith("text/plain"))
        self.assertIn("labdash_info{version=", r.get_data(as_text=True))


class LatencyTests(unittest.TestCase):
    def history(self, week, last_hour):
        h = History(path=":memory:")
        now = int(time.time())
        with h.lock:
            for i in range(week):
                h.conn.execute("INSERT INTO appms VALUES (?,?,?)", (now - 3700 - i * 300, "Media|Jellyfin", 100))
            for i in range(last_hour):
                h.conn.execute("INSERT INTO appms VALUES (?,?,?)", (now - i * 300, "Media|Jellyfin", last_ms))
            h.conn.commit()
        return h

    def test_summary(self):
        global last_ms
        last_ms = 900
        h = self.history(200, 10)
        s = h.latency()["Media|Jellyfin"]
        self.assertEqual((s["n"], s["avg1"]), (210, 900))
        self.assertEqual(len(s["pts"]), 24)

    def test_slow_alert_needs_three_checks_and_history(self):
        sent = []
        n = SimpleNamespace(send=lambda title, *a, **k: sent.append(title), enabled=True, notify_start=False)
        a = Alerts(n, {}, None, AlertSettings(None))
        slow = {"Media|Jellyfin": {"n": 500, "avg7": 100, "avg1": 900, "avg24": 200, "pts": []}}
        for _ in range(2):
            a.evaluate_latency(slow)
        self.assertEqual(sent, [])
        a.evaluate_latency(slow)
        self.assertEqual(sent, ["Slower than usual: Jellyfin"])
        a.evaluate_latency({"Media|Jellyfin": {**slow["Media|Jellyfin"], "n": 20}})
        self.assertEqual(a.counts["slow:Media|Jellyfin"], 0)
        a.evaluate_latency({"x": {"n": 500, "avg7": 100, "avg1": 220, "avg24": 100, "pts": []}})      # a bit slower is normal
        self.assertEqual(a.counts["slow:x"], 0)


last_ms = 900

if __name__ == "__main__":
    unittest.main()
