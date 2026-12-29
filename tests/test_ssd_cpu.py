import json
import os
import tempfile
import time
import unittest
from types import SimpleNamespace

from labdash.alerts import Alerts
from labdash.alertsettings import AlertSettings
from labdash.monitoring import _health, load_facts

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def make():
    sent = []
    n = SimpleNamespace(send=lambda *a, **k: None, enabled=True, notify_start=False)
    a = Alerts(n, {}, None, AlertSettings(None))
    a.send = lambda title, text="", level="info", **k: sent.append((title, text, (level,), k))
    return a, sent


def disk(**kw):
    d = {"dev": "/dev/sda", "model": "Samsung SSD 870 QVO 1TB", "temp": 37, "realloc": 0, "pending": 0, "hours": 30000, "life": 77, "written_tb": 228.2}
    d.update(kw)
    return d


class WearTests(unittest.TestCase):
    def test_health_keeps_life_and_written(self):
        h = _health({"smart": [disk(), {"dev": "/dev/sdb", "model": "x"}], "ts": 5})
        self.assertEqual((h["smart"][0]["life"], h["smart"][0]["written_tb"]), (77, 228.2))
        self.assertIsNone(h["smart"][1]["life"])

    def test_healthy_ssd_is_quiet(self):
        a, sent = make()
        a.evaluate_health(_health({"smart": [disk()], "ts": 5}))
        self.assertEqual(sent, [])

    def test_worn_ssd_warns_once_a_month(self):
        a, sent = make()
        a.evaluate_health(_health({"smart": [disk(life=18)], "ts": 5}))
        a.evaluate_health(_health({"smart": [disk(life=18)], "ts": 6}))
        self.assertEqual(len(sent), 1)
        self.assertIn("18% life left", sent[0][0])
        self.assertIn("228 TB", sent[0][1])

    def test_nearly_dead_ssd_is_bad_and_pings(self):
        a, sent = make()
        a.evaluate_health(_health({"smart": [disk(life=8)], "ts": 5}))
        self.assertEqual(sent[0][2][0], "bad")
        self.assertTrue(sent[0][3].get("ping"))


class CpuFactsTests(unittest.TestCase):
    def write(self, d):
        p = os.path.join(tempfile.mkdtemp(), "facts.json")
        json.dump(d, open(p, "w"))
        return p

    def test_cpu_is_loaded_and_cleaned(self):
        p = self.write({"ts": time.time(), "cpu": {"130": 3.5, "105": 0.4, "9": -1, "x": "junk"}})
        self.assertEqual(load_facts(p)["cpu"], {"130": 3.5, "105": 0.4})
        self.assertEqual(load_facts(None)["cpu"], {})

    def test_stale_facts_hide_cpu(self):
        p = self.write({"ts": time.time() - 99999, "cpu": {"130": 3.5}})
        self.assertEqual(load_facts(p)["cpu"], {})


class ScriptTextTests(unittest.TestCase):
    def test_facts_script_sets_path_and_reports_cpu(self):
        s = open(os.path.join(ROOT, "install", "pve-host-facts.sh"), encoding="utf-8").read().replace("\r\n", "\n")
        self.assertIn("export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin", s)
        self.assertIn('"cpu": {%s}', s)
        self.assertIn("/sys/fs/cgroup/lxc/$id/cpu.stat", s)
        self.assertIn('"life": life, "written_tb": written', s)


if __name__ == "__main__":
    unittest.main()
