import json
import os
import subprocess
import tempfile
import time
import unittest

from labdash.monitoring import _soc, load_facts

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def sample():
    return {"ts": 1000, "agents": {"active": 22, "total": 23, "down": ["backupnode"]}, "levels": {"3": 100, "7": 20, "12": 2},
            "high": [{"ts": "2026-12-21T12:00:00", "level": 12, "rule": "100111", "agent": "honeypot", "text": "Honeypot: login attempt"}],
            "top": [{"rule": "510", "text": "rootcheck", "n": 20}], "honeypot": 3, "suricata": 5}


class SocTests(unittest.TestCase):
    def test_parses_and_clamps(self):
        s = _soc(sample())
        self.assertEqual(s["agents"], {"active": 22, "total": 23, "down": ["backupnode"]})
        self.assertEqual(s["levels"], {"3": 100, "7": 20, "12": 2})
        self.assertEqual(s["high"][0]["level"], 12)
        self.assertEqual((s["honeypot"], s["suricata"]), (3, 5))

    def test_junk_gives_none_or_safe_values(self):
        self.assertIsNone(_soc(None))
        self.assertIsNone(_soc("x"))
        s = _soc({"agents": "kapot", "levels": {"abc": 5, "4": "x"}, "high": ["x", 3], "top": [None]})
        self.assertEqual(s["agents"]["total"], 0)
        self.assertEqual(s["levels"], {"4": 0})
        self.assertEqual(s["high"], [])
        self.assertEqual(s["top"], [])

    def test_only_five_latest_high_alerts(self):
        s = _soc({"high": [{"ts": str(i), "level": 10, "rule": "1", "agent": "a", "text": "t"} for i in range(9)]})
        self.assertEqual([h["ts"] for h in s["high"]], ["4", "5", "6", "7", "8"])

    def test_facts_file_carries_soc(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "f.json")
            json.dump({"ts": time.time(), "soc": sample()}, open(p, "w"))
            self.assertEqual(load_facts(p)["soc"]["agents"]["active"], 22)
            json.dump({"ts": time.time()}, open(p, "w"))
            self.assertIsNone(load_facts(p)["soc"])
        self.assertIsNone(load_facts(None)["soc"])

    def test_script_has_soc_mode_and_valid_syntax(self):
        text = open(os.path.join(ROOT, "install", "pve-host-facts.sh"), encoding="utf-8").read()
        self.assertIn('"${2:-}" = "--soc"', text)
        self.assertIn('"soc": %s, "ops": %s}', text)
        bash = r"C:\Program Files\Git\bin\bash.exe" if os.name == "nt" else "bash"
        if os.path.exists(bash) or os.name != "nt":
            r = subprocess.run([bash, "-n", os.path.join(ROOT, "install", "pve-host-facts.sh")], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()


class AgentAlertTests(unittest.TestCase):
    def make(self):
        from labdash.alerts import Alerts
        from labdash.alertsettings import AlertSettings
        from types import SimpleNamespace
        sent = []
        a = Alerts(SimpleNamespace(send=lambda *x, **k: None, enabled=True, notify_start=False), {}, None, AlertSettings(None))
        a.send = lambda title, text="", level="info", **k: sent.append(title)
        return a, sent

    def soc(self, now, down):
        return {"ts": now, "agents": {"active": 3, "total": 3 + len(down), "down": down}}

    def test_waits_twenty_minutes_then_warns_once(self):
        a, sent = self.make()
        a.evaluate_soc(self.soc(1000, ["backupnode"]), now=1000)
        a.evaluate_soc(self.soc(1900, ["backupnode"]), now=1900)
        self.assertEqual(sent, [])
        a.evaluate_soc(self.soc(2300, ["backupnode"]), now=2300)
        self.assertEqual(sent, ["SOC cannot see backupnode"])
        a.evaluate_soc(self.soc(2600, ["backupnode"]), now=2600)
        self.assertEqual(len(sent), 1)

    def test_reconnect_resets_the_clock(self):
        a, sent = self.make()
        a.evaluate_soc(self.soc(1000, ["a"]), now=1000)
        a.evaluate_soc(self.soc(1500, []), now=1500)
        a.evaluate_soc(self.soc(2300, ["a"]), now=2300)
        a.evaluate_soc(self.soc(2900, ["a"]), now=2900)
        self.assertEqual(sent, [])

    def test_silent_during_safe_update_and_with_old_facts(self):
        a, sent = self.make()
        a.safe_active = lambda: "110"
        a.evaluate_soc(self.soc(1000, ["a"]), now=1000)
        a.evaluate_soc(self.soc(3000, ["a"]), now=3000)
        self.assertEqual(sent, [])
        a.safe_active = lambda: None
        a.evaluate_soc(self.soc(1000, ["a"]), now=9000)   # facts older than 30 minutes
        a.evaluate_soc(None, now=9000)
        self.assertEqual(sent, [])


class ExpectedStoppedTests(AgentAlertTests):
    def test_agent_of_a_container_that_is_off_on_purpose_is_ignored(self):
        a, sent = self.make()
        a.guest_names = {116: "geotest", 105: "immich"}
        a.expected_stopped = {116}
        a.evaluate_soc(self.soc(1000, ["geotest", "immich"]), now=1000)
        a.evaluate_soc(self.soc(2400, ["geotest", "immich"]), now=2400)
        self.assertEqual(sent, ["SOC cannot see immich"])
