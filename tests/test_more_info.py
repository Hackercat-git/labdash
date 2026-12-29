import time
import unittest
from unittest import mock

from labdash import integrations as ig
from labdash.alerts import Alerts
from labdash.backups import overview
from labdash.history import History
from labdash.usage import Usage


class MoreInfoTests(unittest.TestCase):
    def test_world_backup_behind(self):
        a = Alerts.__new__(Alerts)
        a.send, a._cool = mock.Mock(), mock.Mock(return_value=True)
        a.evaluate_crons({"worlds": [{"ct": "136", "changed_ts": 20000, "backup_ts": 1000}]})
        a.evaluate_crons({"worlds": [{"ct": "136", "changed_ts": 2000, "backup_ts": 1000}, {"ct": "1"}]})
        self.assertEqual(a.send.call_count, 1)

    def test_change_of_latest_archive(self):
        items = [{"guest": 1, "time": t, "size": s, "storage": "nas", "node": "pve"} for t, s in ((1, 5e9), (2, 7e9))]
        row = overview({"items": items}, [{"id": 1, "name": "a", "running": True}])["rows"][0]
        self.assertEqual((row["last_size"], row["change"]), (7e9, 2e9))

    def test_wear_forecast_needs_two_weeks_and_a_drop(self):
        u = Usage(History(":memory:"))
        now = time.mktime((2026, 12, 1, 12, 0, 0, 0, 0, -1))
        u.record_wear([{"dev": "/dev/sda", "life": 80}, {"dev": "/dev/sdb", "life": 90}, {"dev": "x"}], now)
        self.assertEqual(u.wear_forecast(), {})
        u.record_wear([{"dev": "/dev/sda", "life": 78}, {"dev": "/dev/sdb", "life": 90}], now + 20 * 86400)
        self.assertEqual(u.wear_forecast(), {"/dev/sda": 780})

    def test_dependabot_is_optional(self):
        def fake(url, headers=None, timeout=None):
            if "search" in url:
                return {"total_count": 0}
            if "dependabot" in url:
                if "o/closed" in url:
                    raise OSError("403")
                return [{}, {}]
            return {"workflow_runs": []}
        ig._gh_cache.clear()
        with mock.patch.object(ig, "_get", fake):
            stats, items = ig.github("https://api.github.com", "k", "o/open,o/closed")
        self.assertEqual(stats[-1]["value"], 2)
        self.assertNotIn("security", items[1]["sub"])
