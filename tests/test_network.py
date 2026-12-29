import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace

from labdash.alerts import Alerts
from labdash.alertsettings import AlertSettings
from labdash.monitoring import _net, load_facts
from labdash.network import LanWatch

A, B, C = "a4:bb:cc:dd:ee:01", "a4:bb:cc:dd:ee:02", "a4:bb:cc:dd:ee:03"


def dev(mac, ip):
    return {"mac": mac, "ip": ip}


class LanWatchTests(unittest.TestCase):
    def watch(self, **kw):
        return LanWatch(os.path.join(tempfile.mkdtemp(), "lan.json"), **kw)

    def test_first_scan_is_the_baseline_then_new_devices(self):
        w = self.watch()
        self.assertEqual(w.update([dev(A, "10.0.0.5")], 1), [])
        self.assertEqual(w.update([dev(A, "10.0.0.5"), dev(B, "10.0.0.9")], 2), [dev(B, "10.0.0.9")])
        w.accept(B, 3)
        self.assertEqual(w.update([dev(A, "10.0.0.5"), dev(B, "10.0.0.9")], 4), [])

    def test_random_addresses_are_never_new(self):
        w = self.watch()
        w.update([dev(A, "10.0.0.5")], 1)
        phone = dev("c2:00:00:00:00:09", "10.0.0.31")           # locally administered: a privacy address
        self.assertEqual(w.update([dev(A, "10.0.0.5"), phone], 2), [])
        v = w.view([phone])[0]
        self.assertEqual((v["random"], v["new"]), (True, False))

    def test_baseline_survives_a_restart(self):
        w = self.watch()
        w.update([dev(A, "10.0.0.5")], 1)
        again = LanWatch(w.path)
        self.assertEqual(again.update([dev(A, "10.0.0.5"), dev(B, "10.0.0.9")], 2), [dev(B, "10.0.0.9")])

    def test_view_names_flags_and_ignores(self):
        w = self.watch(names={A.upper(): "NAS"}, ignore=[C])
        w.update([dev(A, "10.0.0.5")], 1)
        v = w.view([dev(B, "10.0.0.20"), dev(A, "10.0.0.5"), dev(C, "10.0.0.30")])
        self.assertEqual([(d["ip"], d["name"], d["new"]) for d in v], [("10.0.0.5", "NAS", False), ("10.0.0.20", "", True)])

    def test_bad_input(self):
        w = self.watch()
        self.assertEqual(w.update([{"mac": "nope", "ip": "x"}, {}], 1), [])
        with self.assertRaises(ValueError):
            w.accept("zz", 1)


class ParseTests(unittest.TestCase):
    def test_net_is_cleaned(self):
        n = _net({"docker": [{"ct": 107, "name": "web", "image": "nginx", "state": "running", "status": "Up 2h", "restarts": "3", "health": ""}, {"x": 1}],
                  "lan": [{"ip": "10.0.0.2", "mac": "AA:BB:CC:DD:EE:01"}, {"ip": "bad", "mac": "x"}],
                  "attacks": {"requests": 10, "e4xx": 2, "scanners": [{"ip": "1.2.3.4", "hits": 5, "sus": 7, "paths": ["/.env"]}, "junk"]}, "ts": 5})
        self.assertEqual(n["docker"][0]["restarts"], 3)
        self.assertEqual(n["lan"], [{"ip": "10.0.0.2", "mac": "aa:bb:cc:dd:ee:01"}])
        self.assertEqual(n["attacks"]["scanners"][0]["sus"], 7)
        self.assertEqual(_net(None), {"docker": [], "lan": [], "attacks": None, "logs": {"ct": {}, "host": None, "ssh_failed": 0}, "ts": None})
        lg = _net({"logs": {"ct": {"107": {"errors": "9", "top": ["nginx", "x"]}, "bad": 1}, "host": {"errors": 2, "top": []}, "ssh_failed": 4}})["logs"]
        self.assertEqual((lg["ct"], lg["host"]["errors"], lg["ssh_failed"]), ({"107": {"errors": 9, "top": ["nginx", "x"]}}, 2, 4))

    def test_load_facts_without_net(self):
        p = os.path.join(tempfile.mkdtemp(), "f.json")
        open(p, "w").write(json.dumps({"ts": 1}))
        self.assertIsNone(load_facts(p, now=2)["net"]["ts"])


def make():
    sent = []
    n = SimpleNamespace(send=lambda title, text="", *a, **k: sent.append((title, text)), enabled=True, notify_start=False)
    a = Alerts(n, {}, None, AlertSettings(None))
    a.guest_names = {107: "docker"}
    return a, sent


def docker(restarts=0, state="running", health=""):
    return {"ct": "107", "name": "web", "image": "nginx", "state": state, "status": "Up", "restarts": restarts, "health": health}


class AlertTests(unittest.TestCase):
    def test_docker_restart_needs_a_baseline(self):
        a, sent = make()
        a.evaluate_net({"ts": 1, "docker": [docker(5)]})
        self.assertEqual(sent, [])
        a.evaluate_net({"ts": 2, "docker": [docker(7)]})
        self.assertEqual(sent[0][0], "Docker container web restarted 2 time(s)")
        a.evaluate_net({"ts": 3, "docker": [docker(9)]})            # cooldown
        self.assertEqual(len(sent), 1)

    def test_unhealthy_and_restarting(self):
        a, sent = make()
        a.evaluate_net({"ts": 1, "docker": [docker(health="unhealthy")]})
        self.assertEqual(sent[0][0], "Docker container web is unhealthy")
        a2, sent2 = make()
        a2.evaluate_net({"ts": 1, "docker": [docker(state="restarting")]})
        self.assertEqual(sent2[0][0], "Docker container web is restarting")

    def test_log_spike_against_own_norm(self):
        a, sent = make()
        lg = lambda n, ssh=0: {"ct": {"107": {"errors": n, "top": ["nginx"]}}, "host": None, "ssh_failed": ssh}
        a.evaluate_logs(lg(10))                                 # baseline
        a.evaluate_logs(lg(40))                                 # busier but below 100
        self.assertEqual(sent, [])
        a.evaluate_logs(lg(400))
        self.assertEqual([t for t, _ in sent], ["Many errors in the log of docker"])
        a.evaluate_logs(lg(500))
        self.assertEqual(len(sent), 1)                          # once a day

    def test_log_spike_for_a_guest_that_was_quiet(self):
        a, sent = make()
        a.evaluate_logs({"ct": {}, "host": None, "ssh_failed": 0})
        a.evaluate_logs({"ct": {"107": {"errors": 300, "top": ["x"]}}, "host": None, "ssh_failed": 0})
        self.assertEqual(len(sent), 1)

    def test_ssh_failures(self):
        a, sent = make()
        a.evaluate_logs({"ct": {}, "host": None, "ssh_failed": 5})
        self.assertEqual(sent, [])
        a.evaluate_logs({"ct": {}, "host": None, "ssh_failed": 60})
        self.assertEqual([t for t, _ in sent], ["Many failed SSH logins on the host"])

    def test_exited_container_with_old_health_is_not_unhealthy(self):
        a, sent = make()
        a.evaluate_net({"ts": 1, "docker": [docker(state="exited", health="unhealthy")]})
        self.assertEqual(sent, [])

    def test_new_device_is_reported_once(self):
        a, sent = make()
        d = [dev(B, "10.0.0.9")]
        a.evaluate_net({"ts": 1, "docker": []}, d)
        a.evaluate_net({"ts": 2, "docker": []}, d)
        self.assertEqual([s[0] for s in sent], ["New device on your network"])
        self.assertIn("10.0.0.9", sent[0][1])

    def test_probing_only_for_public_addresses(self):
        a, sent = make()
        net = {"ts": 1, "docker": [], "attacks": {"requests": 9, "e4xx": 0, "e5xx": 0, "top_paths": [], "scanners": [
            {"ip": "45.1.2.3", "hits": 30, "sus": 25, "paths": ["/.env", "/wp-login.php"]},
            {"ip": "10.0.0.50", "hits": 30, "sus": 25, "paths": ["/.env"]},
            {"ip": "46.1.2.3", "hits": 3, "sus": 2, "paths": []}]}}
        a.evaluate_net(net)
        a.evaluate_net(net)
        self.assertEqual([s[0] for s in sent], ["Probing from 45.1.2.3"])

    def test_no_facts_no_alerts(self):
        a, sent = make()
        a.evaluate_net(None)
        a.evaluate_net({"ts": None})
        self.assertEqual(sent, [])


class RouteTests(unittest.TestCase):
    def test_accept_route(self):
        from labdash.app import create_app
        d = tempfile.mkdtemp()
        j = lambda n: os.path.join(d, n)
        c = create_app({"apps_store": j("a"), "alert_settings_file": j("s"), "schedules_file": j("r"), "reminders_file": j("m"),
                        "sites_extra_file": j("x")}, history_path=":memory:").test_client()
        self.assertEqual(c.post("/api/lan/accept", json={"mac": A}).status_code, 400)
        self.assertEqual(c.post("/api/lan/accept", json={"mac": "nope"}, headers={"X-Labdash": "1"}).status_code, 400)
        self.assertEqual(c.post("/api/lan/accept", json={"mac": A}, headers={"X-Labdash": "1"}).status_code, 200)


@unittest.skipUnless(hasattr(os, "uname"), "the host script runs on Linux")
class ScriptTests(unittest.TestCase):
    def test_net_block_runs_and_prints_json(self):
        src = open(os.path.join(os.path.dirname(__file__), "..", "install", "pve-host-facts.sh"), encoding="utf-8").read()
        block = re.search(r"python3 - > \"\$STATE/net.json.new\" <<'PY'.*?\n(.*?)\nPY\n", src, re.S).group(1)
        r = subprocess.run([sys.executable, "-c", block], capture_output=True, text=True, timeout=150,
                           env={**os.environ, "LABDASH_LAN": "127.0.0.0/30", "LABDASH_NPM_CT": "999"})
        self.assertEqual(r.returncode, 0, r.stderr)
        d = json.loads(r.stdout)
        self.assertEqual(set(d), {"docker", "lan", "attacks", "logs", "ts"})

    def test_log_parsing_part(self):
        """The regexes of the script against real NPM access-log lines."""
        src = open(os.path.join(os.path.dirname(__file__), "..", "install", "pve-host-facts.sh"), encoding="utf-8").read()
        line = re.search(r'^LINE = (re\.compile\(.*\))$', src, re.M).group(1)
        sus = re.search(r'^SUS = (re\.compile\(.*\))$', src, re.M).group(1)
        env = {"re": re}
        LINE, SUS = eval(line, env), eval(sus, env)
        log = '[20/Dec/2026:15:24:01 +0000] - 404 404 - GET https example.nl "/.env" [Client 45.1.2.3] [Length 153] [Gzip -] [Sent-to 10.0.0.5] "curl/8" "-"'
        m = LINE.match(log)
        self.assertEqual((m.group(2), m.group(6), m.group(7)), ("404", "/.env", "45.1.2.3"))
        self.assertTrue(SUS.search("/.env"))
        self.assertFalse(SUS.search("/index.html"))


if __name__ == "__main__":
    unittest.main()
