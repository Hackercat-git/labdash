import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace

from labdash.alerts import Alerts
from labdash.alertsettings import AlertSettings
from labdash.history import History
from labdash.monitoring import _health, load_facts, temp_trend


def make(cfg=None):
    sent = []
    notifier = SimpleNamespace(send=lambda title, *a, **k: sent.append(title), enabled=True, notify_start=False)
    return Alerts(notifier, {"alerts": cfg or {}}, None, AlertSettings(None)), sent


def health(**kw):
    base = {"smart": [], "restart": {}, "kernel_stale": False, "snapshots": [], "ts": 1}
    base.update(kw)
    return base


def disk(realloc=0, pending=0, temp=35):
    return {"dev": "/dev/sda", "model": "WD", "temp": temp, "realloc": realloc, "pending": pending, "hours": 100}


class ParseTests(unittest.TestCase):
    def test_health_is_cleaned(self):
        h = _health({"smart": [{"dev": "/dev/sda", "model": "M", "temp": "41", "realloc": None, "pending": "2", "hours": "x"}, "junk", {}],
                     "restart": {"101": 3, "102": 0, "x": "no"}, "kernel_stale": 1,
                     "snapshots": [{"id": 101, "name": "pre", "ts": 5}, {"id": 1}], "ts": 9})
        self.assertEqual(h["smart"], [{"dev": "/dev/sda", "model": "M", "temp": 41, "realloc": 0, "pending": 2, "hours": None, "life": None, "written_tb": None}])
        self.assertEqual(h["restart"], {"101": 3})
        self.assertTrue(h["kernel_stale"])
        self.assertEqual(h["snapshots"], [{"id": "101", "name": "pre", "ts": 5}])

    def test_facts_without_health(self):
        p = os.path.join(tempfile.mkdtemp(), "f.json")
        with open(p, "w") as fh:
            json.dump({"ts": 1, "temps": {}, "health": None}, fh)
        self.assertEqual(load_facts(p, now=2)["health"]["smart"], [])
        self.assertIsNone(load_facts(None)["health"]["ts"])


class TrendTests(unittest.TestCase):
    def history(self, values):
        h = History(path=":memory:")
        now = int(time.time())
        with h.lock:
            for i, v in enumerate(values):
                h.conn.execute("INSERT INTO samples VALUES (?,?,?,?,?)", (now - (len(values) - i) * 300, "temp", "pve", v, 0))
            h.conn.commit()
        return h

    def test_stats(self):
        h = self.history([40, 50, 60])
        avg, top, n = h.temp_stats("pve", 24)
        self.assertEqual((avg, top, n), (50.0, 60, 3))
        self.assertIsNone(h.temp_stats("nope", 24))

    def test_trend_needs_enough_samples_and_detects_rise(self):
        self.assertEqual(temp_trend(self.history([50] * 10), {"pve": 80}), {})
        h = self.history([50] * 100 + [58] * 20)
        t = temp_trend(h, {"pve": 81})["pve"]
        self.assertTrue(t["rising"])
        self.assertEqual(t["max24"], 58)
        self.assertFalse(temp_trend(h, {"pve": 52})["pve"]["rising"])

    def test_record_temps_is_rate_limited(self):
        h = History(path=":memory:")
        h.record_temps({"pve": 50})
        h.record_temps({"pve": 51})
        self.assertEqual(h.temp_stats("pve", 1)[2], 1)


class AlertTests(unittest.TestCase):
    def test_smart(self):
        a, sent = make()
        a.evaluate_health(health(smart=[disk(realloc=4)]))
        self.assertEqual(sent, [])                                   # first sight is the baseline
        a.evaluate_health(health(smart=[disk(realloc=9)]))
        self.assertEqual(sent, ["Disk is reallocating sectors: /dev/sda"])
        a.evaluate_health(health(smart=[disk(realloc=9, pending=2)]))
        self.assertEqual(sent[-1], "Disk has unreadable sectors: /dev/sda")
        a.evaluate_health(health(smart=[disk(temp=70)]))
        self.assertEqual(sent[-1], "Disk is hot: /dev/sda 70 C")

    def test_restart_and_kernel_once_per_week(self):
        a, sent = make()
        a.guest_names = {101: "web"}
        a.evaluate_health(health(restart={"101": 4, "pve": 1}, kernel_stale=True))
        self.assertEqual(sorted(sent), ["Reboot needed: the host runs an old kernel", "Restart needed: pve", "Restart needed: web"])
        a.evaluate_health(health(restart={"101": 4}, kernel_stale=True))
        self.assertEqual(len(sent), 3)

    def test_old_snapshots(self):
        a, sent = make({"snapshot_days": 30})
        a.guest_names = {101: "web"}
        now = 1_800_000_000
        a.evaluate_health(health(snapshots=[{"id": "101", "name": "old", "ts": now - 40 * 86400}, {"id": "101", "name": "new", "ts": now - 86400}]), now)
        self.assertEqual(sent, ["Old snapshots (1)"])

    def test_no_facts_no_alerts(self):
        a, sent = make()
        a.evaluate_health(None)
        a.evaluate_health({"ts": None})
        self.assertEqual(sent, [])

    def test_temperature_rise_needs_three_checks(self):
        a, sent = make()
        t = {"pve": {"now": 81, "avg24": 60, "max24": 82, "avg7": 50, "rising": True}}
        a.evaluate_temp_trend(t)
        a.evaluate_temp_trend(t)
        self.assertEqual(sent, [])
        a.evaluate_temp_trend(t)
        self.assertEqual(sent, ["pve runs hotter than usual"])
        a.evaluate_temp_trend({"pve": {**t["pve"], "rising": False}})
        self.assertEqual(a.counts["temprise:pve"], 0)


@unittest.skipUnless(hasattr(os, "uname"), "the host script runs on Linux")
class ScriptTests(unittest.TestCase):
    def test_python_block_runs_and_prints_json(self):
        src = open(os.path.join(os.path.dirname(__file__), "..", "install", "pve-host-facts.sh"), encoding="utf-8").read()
        block = re.search(r"python3 - > \"\$STATE/health.json.new\" <<'PY'.*?\n(.*?)\nPY\n", src, re.S).group(1)
        r = subprocess.run([sys.executable, "-c", block], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        d = json.loads(r.stdout)
        self.assertEqual(set(d), {"smart", "restart", "kernel_stale", "snapshots", "ts"})


if __name__ == "__main__":
    unittest.main()
