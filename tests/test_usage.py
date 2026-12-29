import os
import subprocess
import json
import shutil
import tempfile
import unittest

from labdash.alerts import Alerts
from labdash.history import History
from labdash.monitoring import _ops
from labdash.usage import Usage

NOW = 1798000000
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class UsageTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.u = Usage(History(os.path.join(self.dir, "h.db")))

    def guest(self, disk):
        return [{"id": 5, "running": True, "net_in": 1000, "net_out": 500, "disk_used": disk}]

    def test_traffic_growth_outages_and_playtime(self):
        self.u.record_guests(self.guest(1 << 30), now=NOW - 86400)
        self.u.record_guests(self.guest(2 << 30), now=NOW)          # a day later: the gap is too long to count traffic
        self.u.record_guests(self.guest(2 << 30), now=NOW + 60)
        mc = [{"type": "minecraft", "ok": True, "items": [{"title": "sam"}]}]
        self.u.record_players(mc, now=NOW)
        self.u.record_players(mc, now=NOW + 60)
        self.u.record_internet(False, now=NOW)
        self.u.record_internet(False, now=NOW + 30)
        self.u.record_internet(True, now=NOW + 90)
        s = self.u.summary({"5": "web"}, now=NOW + 100)
        self.assertEqual(s["traffic"], [{"id": "5", "name": "web", "today": 90000.0, "week": 90000.0}])
        self.assertEqual((s["growth"][0]["name"], s["growth"][0]["bytes"]), ("web", 1 << 30))
        self.assertEqual((s["outages"]["n"], s["outages"]["seconds"]), (1, 90))
        self.assertEqual(s["playtime"], [{"player": "sam", "today": 60.0, "week": 60.0}])
        self.u.prune(now=NOW + 100 * 86400)
        self.assertEqual(self.u.summary({}, now=NOW)["playtime"], [])


class CronTests(unittest.TestCase):
    def test_parser_and_alert(self):
        o = _ops({"ts": NOW, "crons": [{"name": "dumps", "ts": NOW, "rc": 127, "seconds": 2}], "worlds": [{"ct": "136", "bytes": 5}]})
        self.assertEqual((o["crons"][0]["rc"], o["worlds"][0]["bytes"]), (127, 5))
        a, sent = Alerts.__new__(Alerts), []
        a.sent, a.cooldown = {}, 60
        a.send = lambda title, *x, **k: sent.append(title)
        a.evaluate_crons(o)
        a.evaluate_crons(o)
        self.assertEqual(sent, ["Cron job failed: dumps"])

    @unittest.skipUnless(shutil.which("sh") and os.name != "nt", "needs a POSIX shell")
    def test_wrapper_records_the_exit_code(self):
        with tempfile.TemporaryDirectory() as d:
            r = subprocess.run(["sh", os.path.join(ROOT, "install", "labdash-run.sh"), "job", "sh", "-c", "exit 3"],
                               env={**os.environ, "LABDASH_STATE": d})
            self.assertEqual(r.returncode, 3)
            with open(os.path.join(d, "cron-status", "job.json")) as f:
                self.assertEqual(json.load(f)["rc"], 3)
